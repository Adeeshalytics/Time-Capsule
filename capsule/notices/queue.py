"""Who wants notices, and which ones wait to be sent."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from capsule.database import Connection

LOCAL = {"localhost", "127.0.0.1"}

type Event = Literal["decision.questioned", "decision.reviewed"]


class AddressRefused(ValueError):
    pass


@dataclass(frozen=True)
class DeadNotice:
    id: UUID
    url: str
    created_at: datetime
    attempts: int
    last_error: str


def check_address(url: str, hosts: Collection[str]) -> None:
    """Only hosts the operator listed, so a caller cannot make the store call anything else."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError as error:
        raise AddressRefused("the address is not valid") from error
    if parts.scheme != "https" and not (parts.scheme == "http" and host in LOCAL):
        raise AddressRefused("the address must use https")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise AddressRefused("the address must not hold a login or a fragment")
    if not {host, f"{host}:{port}"} & set(hosts):
        raise AddressRefused("notices may not be sent to this host")


def subscribe(connection: Connection, caller: str, url: str, hosts: Collection[str]) -> UUID:
    """Send future notices to this address. Asking twice gives the same subscription."""
    check_address(url, hosts)
    with connection.transaction():
        connection.execute(
            "INSERT INTO subscriptions (caller, url) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [caller, url],
        )
        row = connection.execute(
            "SELECT id FROM subscriptions WHERE caller = %s AND url = %s AND ended_at IS NULL",
            [caller, url],
        ).fetchone()
    assert row is not None
    subscription_id: UUID = row[0]
    return subscription_id


def unsubscribe(connection: Connection, caller: str, subscription_id: UUID) -> bool:
    done = connection.execute(
        "UPDATE subscriptions SET ended_at = clock_timestamp()"
        " WHERE id = %s AND caller = %s AND ended_at IS NULL",
        [subscription_id, caller],
    )
    return done.rowcount == 1


def announce(connection: Connection, event: Event, review_id: UUID, **more: str) -> None:
    """Queue a notice for every subscriber. Runs in the transaction of the change it is about."""
    row = connection.execute(
        "SELECT d.id, d.case_id, d.outcome, d.decided_at FROM reviews r"
        " JOIN decisions d ON d.id = r.decision_id WHERE r.id = %s",
        [review_id],
    ).fetchone()
    assert row is not None
    decision_id, case_id, outcome, decided_at = row
    data: dict[str, Any] = {
        "decision_id": str(decision_id),
        "case_id": case_id,
        "outcome": outcome,
        "decided_at": decided_at.isoformat(),
        "review_id": str(review_id),
    }
    connection.execute(
        "INSERT INTO notices (subscription_id, body)"
        " SELECT id, %s FROM subscriptions WHERE ended_at IS NULL",
        [Jsonb({"type": event, "data": data | more})],
    )


def dead_notices(connection: Connection) -> list[DeadNotice]:
    with connection.cursor(row_factory=class_row(DeadNotice)) as cursor:
        return cursor.execute(
            "SELECT n.id, s.url, n.created_at, n.attempts, n.last_error"
            " FROM notices n JOIN subscriptions s ON s.id = n.subscription_id"
            " WHERE n.status = 'dead' ORDER BY n.created_at, n.id"
        ).fetchall()


def resend(connection: Connection, notice_id: UUID | None = None) -> int:
    """Try one dead notice again, or all of them."""
    done = connection.execute(
        "UPDATE notices SET status = 'waiting', attempts = 0, next_attempt_at = clock_timestamp()"
        " WHERE status = 'dead' AND (%s::uuid IS NULL OR id = %s)",
        [notice_id, notice_id],
    )
    return done.rowcount
