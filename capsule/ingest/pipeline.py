from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from capsule.canonical import canonical
from capsule.database import Connection
from capsule.history import NewFact, append
from capsule.ingest.archive import Archive
from capsule.ingest.records import Malformed, Message, Source, Unreadable, parse, to_fact
from capsule.lineage import Lineage
from capsule.privacy import CustomerErased, Vault
from capsule.quality import failures
from capsule.signing import Signer

# One bad record in a small batch is not a bad batch, whatever the percentage says.
FEWEST_TO_STOP = 5


@dataclass(frozen=True)
class Held:
    message: Message
    failed: str
    detail: str
    record: dict[str, Any] | None = None


@dataclass(frozen=True)
class Outcome:
    received: int
    added: int
    repeated: int
    held: int


@dataclass(frozen=True)
class Ingester:
    connection: Connection
    archive: Archive
    vault: Vault
    signer: Signer
    run_id: UUID
    lineage: Lineage = field(default_factory=Lineage)

    def ingest(self, source: Source, messages: Sequence[Message]) -> Outcome:
        """Archive a batch, then add its facts. Safe to repeat after a failure at any point."""
        held: list[Held] = []
        records: list[tuple[Message, dict[str, Any]]] = []
        # Keys are committed before anything encrypted with them is archived.
        with self.connection.transaction():
            for message in messages:
                try:
                    record = parse(source, message.data)
                    records.append((message, self._encrypt(source, record)))
                except Unreadable as error:
                    held.append(Held(message, "readable", str(error)))
                except CustomerErased:
                    held.append(Held(message, "customer_erased", "the customer's data was erased"))
        for item in held:
            if item.failed == "readable":
                self.archive.save_unreadable(item.message.data)

        batch_hash = None
        if records:
            lines = [canonical({"origin": m.origin, "record": record}) for m, record in records]
            batch_hash = self.archive.save_batch(b"\n".join(lines) + b"\n")

        seen = self._held_before([message for message, _ in records])
        repeated = len(seen)
        records = [(m, record) for m, record in records if m.origin not in seen]

        facts: list[tuple[NewFact, Message, dict[str, Any]]] = []
        for message, record in records:
            try:
                facts.append((to_fact(source, record), message, record))
            except Malformed as error:
                held.append(Held(message, "well_formed", str(error), record))
        # A withdrawn version adds no values, so there is nothing to check.
        checked = [item for item in facts if not item[0].withdrawn]
        bad = {
            checked[failure.row][1].origin: failure
            for failure in failures(source.checks, [record for _, _, record in checked])
        }
        for _, message, record in facts:
            if failure := bad.get(message.origin):
                held.append(Held(message, failure.column, failure.detail, record))
        facts = [item for item in facts if item[1].origin not in bad]

        if len(held) >= FEWEST_TO_STOP and len(held) > source.max_bad_rows * len(messages):
            detail = f"{len(held)} of {len(messages)} records in this batch failed"
            held += [Held(message, "batch", detail, record) for _, message, record in facts]
            facts = []
        outcome = self._store(source, len(messages), batch_hash, facts, held, repeated)
        if batch_hash is not None:
            batch = f"batch/{batch_hash}"
            self.lineage.record("ingest", [f"feed/{source.name}"], [batch, "table/quarantine"])
            self.lineage.record(f"store_{source.name}", [batch], [f"facts/{source.name}"])
        return outcome

    def _held_before(self, messages: list[Message]) -> set[str]:
        """Records already in quarantine wait for a person, even if they are sent again."""
        rows = self.connection.execute(
            "SELECT origin FROM quarantine WHERE origin = ANY(%s)", [[m.origin for m in messages]]
        )
        return {row[0] for row in rows}

    def _encrypt(self, source: Source, record: dict[str, Any]) -> dict[str, Any]:
        return self.vault.encrypt(self.connection, record["customer_id"], record, source.personal)

    def _store(
        self,
        source: Source,
        received: int,
        batch_hash: str | None,
        facts: list[tuple[NewFact, Message, dict[str, Any]]],
        held: list[Held],
        repeated: int,
    ) -> Outcome:
        added = 0
        with self.connection.transaction():
            if batch_hash is not None:
                result = append(
                    self.connection,
                    [fact for fact, _, _ in facts],
                    batch_hash=batch_hash,
                    run_id=self.run_id,
                    signer=self.signer,
                    on_conflict="collect",
                )
                added, repeated = len(result.facts), repeated + result.repeated
                conflicts = {id(fact) for fact in result.conflicts}
                held = held + [
                    Held(message, "consistent", "this revision arrived with other content", record)
                    for fact, message, record in facts
                    if id(fact) in conflicts
                ]
            for item in held:
                self.connection.execute(
                    "INSERT INTO quarantine (source, origin, batch_hash, failed, detail, record)"
                    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (origin) DO NOTHING",
                    [
                        source.name,
                        item.message.origin,
                        batch_hash if item.record is not None else None,
                        item.failed,
                        item.detail,
                        Jsonb(item.record) if item.record is not None else None,
                    ],
                )
            if batch_hash is not None:
                self.connection.execute(
                    "INSERT INTO batches (batch_hash, run_id, source, received, added, repeated,"
                    " held) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    [batch_hash, self.run_id, source.name, received, added, repeated, len(held)],
                )
        return Outcome(received, added, repeated, len(held))
