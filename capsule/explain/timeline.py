"""How the answer to a decision's question changed as records arrived."""

from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from uuid import UUID

from psycopg.rows import class_row

from capsule.database import Connection
from capsule.explain.decision import NoSuchDecision
from capsule.features import recalculate
from capsule.history import Fact, position_at


@dataclass(frozen=True)
class Moment:
    at: datetime
    decision: bool
    """Whether this is when the agent was given its context, rather than new records arriving."""
    values: dict[str, str | None]
    """What the store would have said at this moment about the time the agent was answered."""
    facts: list[Fact]


def timeline(connection: Connection, decision_id: UUID) -> list[Moment]:
    """One moment for each batch about this customer, and one for the decision itself."""
    row = connection.execute(
        "SELECT customer_id FROM decisions WHERE id = %s", [decision_id]
    ).fetchone()
    if row is None:
        raise NoSuchDecision(str(decision_id))
    customer_id = row[0]
    served = connection.execute(
        "SELECT DISTINCT ON (i.name) i.name, i.definition_hash, r.served_at"
        " FROM decision_receipts d JOIN receipt_items i USING (receipt_id)"
        " JOIN receipts r ON r.id = d.receipt_id JOIN ledger l ON l.id = d.receipt_id"
        " WHERE d.decision_id = %s AND i.definition_hash IS NOT NULL"
        " ORDER BY i.name, l.number DESC",
        [decision_id],
    ).fetchall()
    last = connection.execute(
        "SELECT max(r.served_at) FROM decision_receipts d JOIN receipts r ON r.id = d.receipt_id"
        " WHERE d.decision_id = %s",
        [decision_id],
    ).fetchone()
    assert last is not None
    answered_at: datetime = last[0]
    answered = position_at(connection, answered_at)
    with connection.cursor(row_factory=class_row(Fact)) as cursor:
        # A corrected record can have belonged to another customer in some of its versions.
        facts = cursor.execute(
            "SELECT * FROM facts WHERE (kind, source_key) IN"
            " (SELECT kind, source_key FROM facts WHERE customer_id = %s) ORDER BY position",
            [customer_id],
        ).fetchall()

    def moment(at: datetime, position: int, arrived: list[Fact], *, decision: bool) -> Moment:
        values = {
            name: recalculate(connection, found, customer_id, served_at, position).value
            for name, found, served_at in served
        }
        return Moment(at, decision, values, arrived)

    before: list[Moment] = []
    after: list[Moment] = []
    for (late, _), batch in groupby(facts, key=lambda f: (f.position > answered, f.batch_hash)):
        arrived = list(batch)
        newest = arrived[-1]
        found = moment(newest.learned_at, newest.position, arrived, decision=False)
        (after if late else before).append(found)
    return [*before, moment(answered_at, answered, [], decision=True), *after]
