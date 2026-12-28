"""Decisions a correction would change, waiting for a person."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from psycopg.rows import class_row

from capsule.database import Connection
from capsule.notices.queue import announce
from capsule.receipts.ledger import add_entry, text
from capsule.signing import Signer

type Resolution = Literal["accepted", "reopened"]


class NoSuchReview(LookupError):
    pass


class AlreadyResolved(ValueError):
    pass


@dataclass(frozen=True)
class Review:
    id: UUID
    decision_id: UUID
    case_id: str
    customer_id: str
    detail: str
    original: str
    control: list[str]
    """What the agent recommends again from the same facts."""
    corrected: list[str]
    """What it recommends from the corrected facts."""
    opened_at: datetime


def open_reviews(connection: Connection, limit: int = 100) -> list[Review]:
    """Unanswered reviews, oldest first, each with the latest replay that changed the decision."""
    with connection.cursor(row_factory=class_row(Review)) as cursor:
        return cursor.execute(
            "SELECT r.id, r.decision_id, d.case_id, d.customer_id, p.detail,"
            " p.original, p.control, p.corrected, r.opened_at"
            " FROM reviews r JOIN decisions d ON d.id = r.decision_id"
            " JOIN LATERAL (SELECT * FROM replays WHERE decision_id = r.decision_id"
            "  AND result = 'changed' ORDER BY created_at DESC LIMIT 1) p ON true"
            " WHERE NOT EXISTS (SELECT 1 FROM review_outcomes o WHERE o.review_id = r.id)"
            " ORDER BY r.opened_at, r.id LIMIT %s",
            [limit],
        ).fetchall()


def resolve(
    connection: Connection,
    signer: Signer,
    review_id: UUID,
    resolution: Resolution,
    *,
    by: str,
    reason: str,
) -> UUID:
    """Sign and store what a person decided. The original decision is never changed."""
    if not by.strip() or not reason.strip():
        raise ValueError("a review needs a name and a reason")
    with connection.transaction():
        # The chain's lock, taken early so that two people cannot both resolve it.
        connection.execute("SELECT pg_advisory_xact_lock(7203114, 3)")
        row = connection.execute(
            "SELECT decision_id FROM reviews WHERE id = %s",
            [review_id],
        ).fetchone()
        if row is None:
            raise NoSuchReview(str(review_id))
        done = connection.execute(
            "SELECT 1 FROM review_outcomes WHERE review_id = %s", [review_id]
        ).fetchone()
        if done:
            raise AlreadyResolved(str(review_id))
        resolved_at: datetime | None = None

        def make_body(_: UUID, now: datetime) -> dict[str, Any]:
            nonlocal resolved_at
            resolved_at = now
            return {
                "review_id": str(review_id),
                "decision_id": str(row[0]),
                "resolution": resolution,
                "resolved_by": by,
                "reason": reason,
                "resolved_at": text(now),
            }

        outcome_id, _ = add_entry(connection, "review", make_body, signer)
        connection.execute(
            "INSERT INTO review_outcomes VALUES (%s, %s, %s, %s, %s)",
            [outcome_id, review_id, resolution, by, resolved_at],
        )
        announce(connection, "decision.reviewed", review_id, resolution=resolution)
    return outcome_id
