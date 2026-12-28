"""Serving context. Nothing is returned unless a receipt for it is stored first."""

from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from psycopg.rows import class_row

from capsule.database import Connection
from capsule.definitions import Context, Lock
from capsule.features import FeatureValue, newest, register
from capsule.policies.search import Passage, search
from capsule.policies.similarity import Embedder, WordHashes
from capsule.receipts.ledger import add_entry, text
from capsule.signing import Signer

type Status = Literal["served", "missing", "too_old", "hidden"]


class UnknownFeature(ValueError):
    pass


class Unexplained(RuntimeError):
    """The online store gave a value that the history of calculations does not contain."""


class Values(Protocol):
    def latest(
        self, connection: Connection, customer_id: str, hashes: Mapping[str, str]
    ) -> dict[str, FeatureValue]: ...


class StoredValues:
    """Serves straight from the table of calculated values, without Feast."""

    def latest(
        self, connection: Connection, customer_id: str, hashes: Mapping[str, str]
    ) -> dict[str, FeatureValue]:
        return newest(connection, customer_id, hashes.values())


@dataclass(frozen=True)
class Item:
    name: str
    status: Status
    value: str | None = None
    age_seconds: int | None = None
    value_id: str | None = None
    definition_hash: str | None = None
    version: int | None = None
    happened_before: str | None = None
    known_up_to: int | None = None
    calculated_at: str | None = None

    def typed(self, context: Context) -> int | str | bool | None:
        """The value as an agent sees it. Decimals stay text, so nothing is rounded."""
        return typed(self.value, context.features[self.name].value_type)


def typed(value: str | None, value_type: str) -> int | str | bool | None:
    if value is None:
        return None
    match value_type:
        case "integer":
            return int(value)
        case "boolean":
            return value == "true"
        case _:
            return value


@dataclass(frozen=True)
class Receipt:
    id: UUID
    served_at: datetime
    items: list[Item]
    passages: list[Passage] = field(default_factory=list)


def serve(
    connection: Connection,
    context: Context,
    values: Values,
    signer: Signer,
    *,
    caller: str,
    case_id: str,
    step: str,
    customer_id: str,
    features: Collection[str] | None = None,
    policy_question: str | None = None,
    embedder: Embedder | None = None,
) -> Receipt:
    """Store a signed receipt for one customer's context, then return what it says."""
    asked = set(context.features if features is None else features)
    if unknown := asked - context.features.keys():
        raise UnknownFeature(", ".join(sorted(unknown)))
    allowed = context.features_for(caller)
    # Worked out before the chain is locked, because a large model takes a while.
    vector = (embedder or WordHashes()).embed([policy_question])[0] if policy_question else None
    with connection.transaction():
        hashes = register(connection, context)
        wanted = {name: hashes[name] for name in asked & allowed}
        found = values.latest(connection, customer_id, wanted) if wanted else {}
        served_at: datetime | None = None
        items: list[Item] = []
        passages: list[Passage] = []
        limit = max((d.top_k for d in context.documents.values()), default=0)

        def make_body(_: UUID, now: datetime) -> dict[str, Any]:
            nonlocal served_at, items, passages
            served_at = now
            items = [
                _item(context, name, wanted[name], found.get(name), now)
                if name in allowed
                else Item(name, "hidden")
                for name in sorted(asked)
            ]
            if policy_question is not None:
                passages = search(
                    connection,
                    policy_question,
                    caller=caller,
                    documents=context.documents,
                    at=now,
                    known_at=now,
                    embedder=embedder or WordHashes(),
                    limit=limit,
                    vector=vector,
                )
            return {
                "caller": caller,
                "case_id": case_id,
                "step": step,
                "customer_id": customer_id,
                "context": context.name,
                "context_version": context.version,
                "context_hash": Lock.of(context).hash,
                "served_at": text(now),
                "features": [asdict(item) for item in items],
                "policy_question": policy_question,
                "policy_search": None
                if policy_question is None
                else {"documents": sorted(context.documents), "limit": limit},
                "passages": [
                    {
                        "passage_id": str(passage.id),
                        "document": passage.document,
                        "version": passage.version,
                        "section": passage.section,
                        "content_hash": passage.content_hash,
                    }
                    for passage in passages
                ],
            }

        receipt_id, body = add_entry(connection, "receipt", make_body, signer)
        assert served_at is not None
        connection.execute(
            "INSERT INTO receipts VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [receipt_id, case_id, step, customer_id, caller, body["context_hash"], served_at],
        )
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO receipt_items VALUES (%s, %s, %s, %s, %s)",
                [[receipt_id, i.name, i.status, i.value_id, i.definition_hash] for i in items],
            )
            cursor.executemany(
                "INSERT INTO receipt_passages VALUES (%s, %s)",
                [[receipt_id, passage.id] for passage in passages],
            )
    return Receipt(receipt_id, served_at, items, passages)


def _item(
    context: Context, name: str, definition_hash: str, found: FeatureValue | None, now: datetime
) -> Item:
    feature = context.features[name]
    if found is None:
        return Item(name, "missing", definition_hash=definition_hash, version=feature.version)
    age = now - found.happened_before
    status: Status = "served"
    if found.value is None:
        status = "missing"
    elif age > feature.max_age:
        status = "too_old"
    return Item(
        name=name,
        status=status,
        value=found.value if status == "served" else None,
        age_seconds=max(0, int(age.total_seconds())),
        value_id=str(found.id),
        definition_hash=found.definition_hash,
        version=feature.version,
        happened_before=text(found.happened_before),
        known_up_to=found.known_up_to,
        calculated_at=text(found.calculated_at),
    )


def explained(
    connection: Connection, online: Mapping[str, tuple[str | None, UUID]]
) -> dict[str, FeatureValue]:
    """Match online values with the calculations they came from, or refuse to serve them."""
    with connection.cursor(row_factory=class_row(FeatureValue)) as cursor:
        rows = cursor.execute(
            "SELECT * FROM feature_values WHERE id = ANY(%s)",
            [[value_id for _, value_id in online.values()]],
        ).fetchall()
    stored = {row.id: row for row in rows}
    result = {}
    for name, (value, value_id) in online.items():
        row = stored.get(value_id)
        if row is None or row.feature != name or row.value != value:
            raise Unexplained(name)
        result[name] = row
    return result
