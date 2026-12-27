"""What a person can do with a held record."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from capsule.database import Connection
from capsule.history import ConflictingFact, append
from capsule.ingest.records import Malformed, Source, to_fact
from capsule.signing import Signer


class CannotRelease(ValueError):
    pass


def release(
    connection: Connection,
    held_id: int,
    *,
    sources: Mapping[str, Source],
    by: str,
    note: str,
    run_id: UUID,
    signer: Signer,
) -> UUID:
    """Add a held record to the history.

    It counts as learned now, not when it was held, because nothing could have used it before.
    """
    with connection.transaction():
        held = _lock(connection, held_id)
        if held["record"] is None:
            raise CannotRelease("its content was not kept")
        try:
            fact = to_fact(sources[held["source"]], held["record"])
            added = append(
                connection, [fact], batch_hash=held["batch_hash"], run_id=run_id, signer=signer
            )
        except Malformed as error:
            raise CannotRelease(str(error)) from error
        except ConflictingFact as error:
            raise CannotRelease(f"{error} is already stored with other content") from error
        if added.facts:
            fact_id = added.facts[0].fact_id
        else:
            row = connection.execute(
                "SELECT fact_id FROM facts WHERE kind = %s AND source_key = %s AND revision = %s",
                [fact.kind, fact.source_key, fact.revision],
            ).fetchone()
            assert row is not None
            fact_id = row[0]
        _resolve(connection, held_id, "released", by, note, fact_id)
    return fact_id


def reject(connection: Connection, held_id: int, *, by: str, note: str) -> None:
    with connection.transaction():
        _lock(connection, held_id)
        _resolve(connection, held_id, "rejected", by, note, None)


def _lock(connection: Connection, held_id: int) -> dict[str, Any]:
    with connection.cursor(row_factory=dict_row) as cursor:
        held = cursor.execute(
            "SELECT source, batch_hash, record, status FROM quarantine WHERE id = %s FOR UPDATE",
            [held_id],
        ).fetchone()
    if held is None:
        raise KeyError(held_id)
    if held["status"] != "held":
        raise CannotRelease(f"it was already {held['status']}")
    return held


def _resolve(
    connection: Connection, held_id: int, status: str, by: str, note: str, fact_id: UUID | None
) -> None:
    connection.execute(
        "UPDATE quarantine SET status = %s, resolved_by = %s, note = %s, fact_id = %s,"
        " resolved_at = clock_timestamp() WHERE id = %s",
        [status, by, note, fact_id, held_id],
    )
