"""Running each POST once, however often it is sent."""

from collections.abc import Callable, Mapping
from typing import Any

from psycopg.types.json import Jsonb

from capsule.api.errors import Problem
from capsule.canonical import digest
from capsule.database import Connection

KEPT_FOR = "24 hours"


def once(
    connection: Connection,
    caller: str,
    key: str,
    request: Mapping[str, Any],
    work: Callable[[], tuple[int, dict[str, Any]]],
) -> tuple[int, dict[str, Any]]:
    """Do the work and save its answer in one transaction, or return the saved answer.

    A second copy arriving during the first waits for it, then gets the same answer.
    """
    request_hash = digest(request)
    with connection.transaction():
        connection.execute(
            f"DELETE FROM idempotency WHERE caller = %s AND key = %s"
            f" AND created_at < clock_timestamp() - interval '{KEPT_FOR}'".encode(),
            [caller, key],
        )
        first = connection.execute(
            "INSERT INTO idempotency (caller, key, request_hash) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING",
            [caller, key, request_hash],
        ).rowcount
        if not first:
            row = connection.execute(
                "SELECT request_hash, status, response FROM idempotency"
                " WHERE caller = %s AND key = %s",
                [caller, key],
            ).fetchone()
            assert row is not None
            if row[0] != request_hash:
                raise Problem(422, "This Idempotency-Key was used for a different request")
            return row[1], row[2]
        status, response = work()
        connection.execute(
            "UPDATE idempotency SET status = %s, response = %s WHERE caller = %s AND key = %s",
            [status, Jsonb(response), caller, key],
        )
    return status, response
