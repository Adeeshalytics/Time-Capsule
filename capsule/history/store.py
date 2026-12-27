from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from capsule.canonical import canonical
from capsule.database import Connection
from capsule.history import chain
from capsule.signing import Signer

type Reason = Literal["new", "late", "corrected", "withdrawn"]


@dataclass(frozen=True)
class NewFact:
    kind: str
    source_key: str
    customer_id: str
    happened_at: datetime
    value: Mapping[str, Any]
    revision: int = 1
    withdrawn: bool = False


@dataclass(frozen=True)
class Fact:
    position: int
    fact_id: UUID
    kind: str
    source_key: str
    revision: int
    customer_id: str
    value: dict[str, Any]
    happened_at: datetime
    learned_at: datetime
    replaces: UUID | None
    reason: Reason
    batch_hash: str
    run_id: UUID


@dataclass(frozen=True)
class Added:
    facts: list[Fact]
    repeated: int


class ConflictingFact(ValueError):
    """The same revision of a record arrived twice with different content."""


def append(
    connection: Connection,
    facts: Sequence[NewFact],
    *,
    batch_hash: str,
    run_id: UUID,
    signer: Signer,
) -> Added:
    """Add facts and sign them, in one transaction. Exact repeats are ignored."""
    for fact in facts:
        canonical(asdict(fact))
    added: list[Fact] = []
    with connection.transaction(), connection.cursor(row_factory=class_row(Fact)) as cursor:
        for fact in facts:
            cursor.execute(
                """
                INSERT INTO facts (kind, source_key, revision, customer_id, value,
                                   happened_at, reason, batch_hash, run_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (kind, source_key, revision) DO NOTHING
                RETURNING *
                """,
                [
                    fact.kind,
                    fact.source_key,
                    fact.revision,
                    fact.customer_id,
                    Jsonb(dict(fact.value)),
                    fact.happened_at,
                    "withdrawn" if fact.withdrawn else "new",
                    batch_hash,
                    run_id,
                ],
            )
            stored = cursor.fetchone()
            if stored is None:
                _check_repeat(connection, fact)
            else:
                added.append(stored)
        if added:
            chain.add_link(connection, added, signer)
    return Added(facts=added, repeated=len(facts) - len(added))


def _check_repeat(connection: Connection, fact: NewFact) -> None:
    with connection.cursor(row_factory=class_row(Fact)) as cursor:
        stored = cursor.execute(
            "SELECT * FROM facts WHERE kind = %s AND source_key = %s AND revision = %s",
            [fact.kind, fact.source_key, fact.revision],
        ).fetchone()
    assert stored is not None
    same = (
        stored.customer_id == fact.customer_id
        and stored.happened_at == fact.happened_at
        and stored.value == dict(fact.value)
        and (stored.reason == "withdrawn") == fact.withdrawn
    )
    if not same:
        raise ConflictingFact(f"{fact.kind} {fact.source_key} revision {fact.revision}")


def facts_as_of(
    connection: Connection,
    happened_before: datetime,
    known_up_to: int,
    customer_id: str | None = None,
) -> list[Fact]:
    """Facts that had happened by one moment, as the store knew them at one position."""
    with connection.cursor(row_factory=class_row(Fact)) as cursor:
        return cursor.execute(
            "SELECT * FROM facts_as_of(%s, %s, %s)", [happened_before, known_up_to, customer_id]
        ).fetchall()


def position_at(connection: Connection, moment: datetime) -> int:
    """The last position the store had learned by `moment`. Waits for unfinished writes."""
    row = connection.execute("SELECT position_at(%s)", [moment]).fetchone()
    assert row is not None
    return int(row[0])


def latest_position(connection: Connection) -> int:
    row = connection.execute("SELECT coalesce(max(position), 0) FROM facts").fetchone()
    assert row is not None
    return int(row[0])
