"""What an agent was given, what the store knew, and what was true, for one decision."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from psycopg.rows import class_row

from capsule.database import Connection
from capsule.features import recalculate
from capsule.history import Fact, latest_position, position_at
from capsule.receipts.ledger import is_genuine
from capsule.signing import Verifier


class NoSuchDecision(LookupError):
    pass


class Cause(StrEnum):
    SLOW_PIPELINE = "slow pipeline"
    LATE_DATA = "late or corrected data"


@dataclass(frozen=True)
class FeatureAnswer:
    name: str
    status: str
    served: str | None
    known: str | None
    true: str | None
    calculated_at: str | None
    causes: list[Cause]
    facts: list[Fact]
    """The facts learned after the agent was answered that changed the answer."""


@dataclass(frozen=True)
class ShownPassage:
    """A policy passage as the agent saw it, whatever the policy says today."""

    document: str
    version: int
    section: str
    content: str
    cited: bool


@dataclass(frozen=True)
class Explanation:
    decision_id: UUID
    case_id: str
    customer_id: str
    outcome: str
    reason: str
    agent: str
    agent_version: str
    decided_at: datetime
    genuine: bool
    """Whether the decision and all its receipts still match their signatures."""
    erased: bool
    """Whether the customer's personal data was destroyed, so not everything can be shown."""
    known_up_to: int
    """The last fact the store held when the agent was given its context."""
    true_up_to: int
    receipt_ids: list[UUID]
    features: list[FeatureAnswer]
    passages: list[ShownPassage]
    dropped_citations: list[str]
    """Passages the agent cited but was never shown."""


def latest_decision(connection: Connection, case_id: str) -> UUID:
    row = connection.execute(
        "SELECT id FROM decisions WHERE case_id = %s ORDER BY decided_at DESC LIMIT 1", [case_id]
    ).fetchone()
    if row is None:
        raise NoSuchDecision(case_id)
    decision_id: UUID = row[0]
    return decision_id


def explain(connection: Connection, decision_id: UUID, verifier: Verifier) -> Explanation:
    row = connection.execute(
        "SELECT l.body, d.decided_at FROM decisions d JOIN ledger l USING (id) WHERE d.id = %s",
        [decision_id],
    ).fetchone()
    if row is None:
        raise NoSuchDecision(str(decision_id))
    body, decided_at = row
    receipts = connection.execute(
        "SELECT l.id, l.body, r.served_at FROM decision_receipts d"
        " JOIN ledger l ON l.id = d.receipt_id JOIN receipts r ON r.id = d.receipt_id"
        " WHERE d.decision_id = %s ORDER BY l.number",
        [decision_id],
    ).fetchall()
    true_up_to = latest_position(connection)

    # If a fact was served more than once, the last one is what the agent decided on.
    items: dict[str, tuple[dict[str, Any], datetime]] = {}
    for _, receipt, served_at in receipts:
        items |= {item["name"]: (item, served_at) for item in receipt["features"]}
    receipt_ids = [receipt_id for receipt_id, _, _ in receipts]
    entries = [decision_id, *receipt_ids]
    return Explanation(
        decision_id=decision_id,
        case_id=body["case_id"],
        customer_id=body["customer_id"],
        outcome=body["outcome"],
        reason=body["reason"],
        agent=body["agent"],
        agent_version=body["agent_version"],
        decided_at=decided_at,
        genuine=all(is_genuine(connection, entry, verifier) for entry in entries),
        erased=_erased(connection, body["customer_id"]),
        known_up_to=position_at(connection, receipts[-1][2]),
        true_up_to=true_up_to,
        receipt_ids=receipt_ids,
        features=[
            _answer(connection, *items[name], body["customer_id"], true_up_to)
            for name in sorted(items)
        ],
        passages=_passages(connection, decision_id, body.get("citations", [])),
        dropped_citations=body.get("dropped_citations", []),
    )


def _passages(
    connection: Connection, decision_id: UUID, citations: Collection[str]
) -> list[ShownPassage]:
    rows = connection.execute(
        "SELECT DISTINCT p.id, v.document, v.version, p.number, p.section, p.content"
        " FROM decision_receipts d JOIN receipt_passages r USING (receipt_id)"
        " JOIN passages p ON p.id = r.passage_id JOIN document_versions v ON v.id = p.version_id"
        " WHERE d.decision_id = %s ORDER BY v.document, v.version, p.number",
        [decision_id],
    )
    return [
        ShownPassage(document, version, section, content, str(passage_id) in citations)
        for passage_id, document, version, _, section, content in rows
    ]


def _erased(connection: Connection, customer_id: str) -> bool:
    row = connection.execute(
        "SELECT destroyed_at IS NOT NULL FROM customer_keys WHERE customer_id = %s", [customer_id]
    ).fetchone()
    return bool(row and row[0])


def _answer(
    connection: Connection,
    item: dict[str, Any],
    served_at: datetime,
    customer_id: str,
    true_up_to: int,
) -> FeatureAnswer:
    if item["definition_hash"] is None:
        # Hidden by access rules, so the receipt names no definition.
        return FeatureAnswer(item["name"], item["status"], None, None, None, None, [], [])
    definition = item["definition_hash"]
    known_up_to = position_at(connection, served_at)
    known = recalculate(connection, definition, customer_id, served_at, known_up_to)
    true = recalculate(connection, definition, customer_id, served_at, true_up_to)
    causes, facts = [], []
    if item["status"] in ("served", "missing") and item["value"] != known.value:
        causes.append(Cause.SLOW_PIPELINE)
    if known.value != true.value:
        causes.append(Cause.LATE_DATA)
        facts = _new_versions(connection, known.fact_ids, true.fact_ids, known_up_to, true_up_to)
    return FeatureAnswer(
        name=item["name"],
        status=item["status"],
        served=item["value"],
        known=known.value,
        true=true.value,
        calculated_at=item["calculated_at"],
        causes=causes,
        facts=facts,
    )


def _new_versions(
    connection: Connection,
    before: Collection[UUID],
    after: Collection[UUID],
    known_up_to: int,
    true_up_to: int,
) -> list[Fact]:
    """Facts that joined the calculation, and the versions that removed one from it."""
    with connection.cursor(row_factory=class_row(Fact)) as cursor:
        return cursor.execute(
            """
            SELECT later.* FROM facts later
            WHERE later.position > %(known)s AND later.position <= %(true)s
              AND (later.fact_id = ANY(%(joined)s) OR EXISTS (
                  SELECT 1 FROM facts gone
                  WHERE gone.kind = later.kind AND gone.source_key = later.source_key
                    AND gone.fact_id = ANY(%(left)s)
              ))
            ORDER BY later.position
            """,
            {
                "known": known_up_to,
                "true": true_up_to,
                "joined": list(set(after) - set(before)),
                "left": list(set(before) - set(after)),
            },
        ).fetchall()
