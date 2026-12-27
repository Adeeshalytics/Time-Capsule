"""The signed chain that every receipt and decision joins."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from capsule.canonical import digest
from capsule.database import Connection
from capsule.signing import Signer, Verifier

PURPOSE = "ledger"
START = "0" * 64

type Kind = Literal["receipt", "decision", "past_reading", "review"]


def add_entry(
    connection: Connection,
    kind: Kind,
    make_body: Callable[[UUID, datetime], Mapping[str, Any]],
    signer: Signer,
) -> tuple[UUID, Mapping[str, Any]]:
    """Sign a record and add it to the chain. Must run inside a transaction.

    The body is made while holding the chain's lock, so its time follows the entry before it.
    """
    connection.execute("SELECT pg_advisory_xact_lock(7203114, 3)")
    last = connection.execute(
        "SELECT number, hash FROM ledger ORDER BY number DESC LIMIT 1"
    ).fetchone()
    number, previous_hash = (last[0] + 1, last[1]) if last else (1, START)
    clock = connection.execute("SELECT clock_timestamp()").fetchone()
    assert clock is not None
    entry_id = uuid4()
    body = make_body(entry_id, clock[0])
    entry_hash = hash_entry(number, entry_id, kind, body, previous_hash)
    connection.execute(
        "INSERT INTO ledger VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        [
            number,
            entry_id,
            kind,
            Jsonb(body),
            previous_hash,
            entry_hash,
            signer.key_id,
            signer.sign(PURPOSE, entry_hash),
        ],
    )
    return entry_id, body


def is_genuine(connection: Connection, entry_id: UUID, verifier: Verifier) -> bool:
    """Whether one stored entry still matches its hash and signature."""
    row = connection.execute(
        "SELECT number, id, kind, body, previous_hash, hash, key_id, signature FROM ledger"
        " WHERE id = %s",
        [entry_id],
    ).fetchone()
    if row is None:
        return False
    number, stored_id, kind, body, previous_hash, entry_hash, key_id, signature = row
    return hash_entry(
        number, stored_id, kind, body, previous_hash
    ) == entry_hash and verifier.accepts(key_id, PURPOSE, entry_hash, bytes(signature))


def hash_entry(
    number: int, entry_id: UUID, kind: str, body: Mapping[str, Any], previous_hash: str
) -> str:
    return digest(
        {
            "number": number,
            "id": entry_id,
            "kind": kind,
            "body": body,
            "previous_hash": previous_hash,
        }
    )


def text(moment: datetime) -> str:
    """A time as it appears in a signed body, where only text survives storage unchanged."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds")
