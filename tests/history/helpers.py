from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from capsule.database import Connection
from capsule.history import Added, NewFact, append
from capsule.signing import Signer

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
RUN = UUID(int=1)


def minutes(count: int) -> datetime:
    return NOON + timedelta(minutes=count)


def fact(key: str = "t1", revision: int = 1, **changes: Any) -> NewFact:
    details: dict[str, Any] = {
        "kind": "transactions",
        "source_key": key,
        "revision": revision,
        "customer_id": "c1",
        "happened_at": NOON,
        "value": {"amount": "500.00"},
    }
    return NewFact(**(details | changes))


def add(connection: Connection, signer: Signer, *facts: NewFact, batch: str = "batch") -> Added:
    return append(connection, facts, batch_hash=batch, run_id=RUN, signer=signer)
