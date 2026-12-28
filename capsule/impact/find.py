"""Finding past decisions that a late fact, a correction or a wrong formula affects."""

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from capsule.database import Connection
from capsule.features import recalculate
from capsule.history import position_at

POLICY = "policy:"
"""Marks an effect on a policy document, where the values are its versions."""


class UnknownChange(LookupError):
    pass


class Cause(StrEnum):
    LATE_DATA = "late data"
    """The fact was not in the store when the agent was given its context."""
    SLOW_PIPELINE = "slow pipeline"
    """The fact was in the store, but the value served had not been recalculated."""
    WRONG_FORMULA = "wrong formula"
    POLICY_CHANGE = "policy change"
    """Another policy version applied at the time, but was stored too late to be shown."""


@dataclass(frozen=True)
class Effect:
    decision_id: UUID
    case_id: str
    feature: str
    served: str | None
    before: str | None
    """The value without the change, for the moment the agent was given its context."""
    after: str | None
    """The value with the change, for the same moment."""
    cause: Cause


@dataclass(frozen=True)
class Impact:
    run_id: UUID
    considered: int
    """Decisions the change could have reached."""
    effects: list[Effect]
    """One for each value that really changes, by decision and feature."""

    @property
    def decisions(self) -> list[UUID]:
        return list(dict.fromkeys(effect.decision_id for effect in self.effects))


@dataclass(frozen=True)
class _Use:
    """One value a decision was based on.

    What counts is when it was served. A block can wait days for approval, and nothing that happened
    or arrived in those days was part of the agent's choice.
    """

    decision_id: UUID
    case_id: str
    customer_id: str
    served_at: datetime
    feature: str
    definition_hash: str
    served: str | None
    happened_before: datetime | None
    known_up_to: int


def positions_of(connection: Connection, change: str) -> list[int]:
    """The positions a batch hash, an ingestion run or a fact ID stands for."""
    rows = connection.execute(
        "SELECT position FROM facts"
        " WHERE batch_hash = %(id)s OR run_id::text = %(id)s OR fact_id::text = %(id)s"
        " ORDER BY position",
        {"id": change},
    ).fetchall()
    if not rows:
        raise UnknownChange(change)
    return [row[0] for row in rows]


def of_facts(connection: Connection, positions: Sequence[int]) -> Impact:
    """Decisions whose values these facts change.

    Every decision about a customer the facts touch is recalculated, including the old owner of a
    moved record. Guessing which values matter would miss some: a sighting from days ago can turn a
    new phone into an old one, and any first record turns an unknown count into zero.
    """
    if not positions:
        raise UnknownChange("no facts")
    changed: dict[str, dict[int, datetime]] = {}
    for customer_id, position, happened_at in connection.execute(
        "SELECT DISTINCT version.customer_id, changed.position, changed.happened_at"
        " FROM facts changed JOIN facts version USING (kind, source_key)"
        " WHERE changed.position = ANY(%s)",
        [list(positions)],
    ):
        changed.setdefault(customer_id, {})[position] = happened_at
    uses = _uses(connection, "d.customer_id = ANY(%s)", list(changed))
    effects = []
    for use in uses:
        effect = _effect_of_facts(connection, use, changed[use.customer_id])
        if effect is not None:
            effects.append(effect)
    return _save(connection, {"positions": list(_ranges(positions))}, uses, effects)


def of_formula(connection: Connection, wrong_hash: str, right_hash: str) -> Impact:
    """Decisions whose values differ when a corrected definition replaces the one they used."""
    uses = _uses(connection, "i.definition_hash = %s", wrong_hash)
    effects = []
    for use in uses:
        at = (use.customer_id, use.served_at, position_at(connection, use.served_at))
        before = recalculate(connection, wrong_hash, *at).value
        after = recalculate(connection, right_hash, *at).value
        if before != after:
            effects.append(_effect(use, before, after, Cause.WRONG_FORMULA))
    return _save(connection, {"wrong": wrong_hash, "right": right_hash}, uses, effects)


def of_policy(connection: Connection, document: str) -> Impact:
    """Decisions that were shown another version than the one that applied, as we know today.

    An agent may have been shown nothing, because no version was stored yet. Such a decision counts
    when a version that applied arrived later and the agent may read it.
    """
    rows = connection.execute(_POLICY_USES.encode(), {"document": document}).fetchall()
    name = f"{POLICY}{document}"
    uses, effects = [], []
    for decision_id, case_id, customer_id, served_at, shown, applied in rows:
        before, after = (None if v is None else str(v) for v in (shown, applied))
        use = _Use(decision_id, case_id, customer_id, served_at, name, "", before, None, 0)
        uses.append(use)
        if before != after:
            effects.append(_effect(use, before, after, Cause.POLICY_CHANGE))
    return _save(connection, {"policy": document}, uses, effects)


# The version that applied is chosen as a search chooses it: the newest one, unless it had expired.
_POLICY_USES = """
WITH asked AS (
    -- An agent that asked twice decided on the last answer.
    SELECT DISTINCT ON (d.id) d.id, d.case_id, d.customer_id, r.id AS receipt_id, r.served_at,
           r.caller, l.body->'policy_search'->'documents' AS documents
    FROM decisions d
    JOIN decision_receipts dr ON dr.decision_id = d.id
    JOIN receipts r ON r.id = dr.receipt_id
    JOIN ledger l ON l.id = r.id
    WHERE l.body->>'policy_question' IS NOT NULL
    ORDER BY d.id, l.number DESC
)
SELECT asked.id, asked.case_id, asked.customer_id, asked.served_at, shown.version,
       CASE WHEN newest.applies_until IS NULL OR newest.applies_until > asked.served_at
            THEN newest.version END
FROM asked
LEFT JOIN LATERAL (
    SELECT v.version FROM receipt_passages rp
    JOIN passages p ON p.id = rp.passage_id JOIN document_versions v ON v.id = p.version_id
    WHERE rp.receipt_id = asked.receipt_id AND v.document = %(document)s LIMIT 1
) AS shown ON true
LEFT JOIN LATERAL (
    SELECT * FROM document_versions v
    WHERE v.document = %(document)s AND v.applies_from <= asked.served_at
    ORDER BY v.applies_from DESC, v.version DESC LIMIT 1
) AS newest ON true
WHERE shown.version IS NOT NULL OR (
    newest.learned_at > asked.served_at
    -- Older receipts do not say which documents were searched.
    AND coalesce(asked.documents ? %(document)s, true)
    AND (SELECT allowed FROM document_grants g
         WHERE g.caller = asked.caller AND g.document = %(document)s
         ORDER BY g.number DESC LIMIT 1)
)
ORDER BY asked.served_at, asked.id
"""


def _effect_of_facts(
    connection: Connection, use: _Use, changed: Mapping[int, datetime]
) -> Effect | None:
    """Compare the value with and without the changed facts the agent's value did not include."""
    absent = [position for position in changed if position > use.known_up_to]
    # Already stored when the value was calculated, but dated later than that.
    unseen = [
        position
        for position, happened_at in changed.items()
        if position <= use.known_up_to
        and use.happened_before is not None
        and happened_at > use.happened_before
    ]
    if not absent and not unseen:
        return None
    known_up_to = max([use.known_up_to, *absent])

    def value(absent: Collection[int] = (), unseen: Collection[int] = ()) -> str | None:
        return recalculate(
            connection,
            use.definition_hash,
            use.customer_id,
            use.served_at,
            known_up_to,
            absent=absent,
            unseen=unseen,
        ).value

    before, after = value(absent, unseen), value()
    if before == after:
        return None
    known_then = position_at(connection, use.served_at)
    late = [position for position in absent if position > known_then]
    cause = Cause.LATE_DATA if late and value(late) != after else Cause.SLOW_PIPELINE
    return _effect(use, before, after, cause)


def _effect(use: _Use, before: str | None, after: str | None, cause: Cause) -> Effect:
    return Effect(use.decision_id, use.case_id, use.feature, use.served, before, after, cause)


def _ranges(positions: Iterable[int]) -> Iterator[tuple[int, int]]:
    """Runs of neighbouring positions, to keep the stored record short."""
    ordered = sorted(set(positions))
    first = last = ordered[0]
    for position in ordered[1:]:
        if position != last + 1:
            yield first, last
            first = position
        last = position
    yield first, last


_USES = """
SELECT DISTINCT ON (d.decided_at, d.id, i.name)
       d.id AS decision_id, d.case_id, d.customer_id, s.served_at,
       i.name AS feature, i.definition_hash,
       CASE WHEN i.status = 'served' THEN v.value END AS served,
       v.happened_before, coalesce(v.known_up_to, 0) AS known_up_to
FROM decisions d
JOIN decision_receipts r ON r.decision_id = d.id
JOIN receipts s ON s.id = r.receipt_id
JOIN ledger l ON l.id = r.receipt_id
JOIN receipt_items i ON i.receipt_id = r.receipt_id
LEFT JOIN feature_values v ON v.id = i.value_id
WHERE i.definition_hash IS NOT NULL AND {}
-- When a value was served twice, the agent decided on the last one.
ORDER BY d.decided_at, d.id, i.name, l.number DESC
"""


def _uses(connection: Connection, condition: str, value: object) -> list[_Use]:
    with connection.cursor(row_factory=class_row(_Use)) as cursor:
        return cursor.execute(_USES.format(condition).encode(), [value]).fetchall()


def _save(
    connection: Connection, change: dict[str, Any], uses: Sequence[_Use], effects: list[Effect]
) -> Impact:
    considered = len({use.decision_id for use in uses})
    affected = len({effect.decision_id for effect in effects})
    with connection.transaction():
        row = connection.execute(
            "INSERT INTO impact_runs (change, considered, affected) VALUES (%s, %s, %s)"
            " RETURNING id",
            [Jsonb(change), considered, affected],
        ).fetchone()
        assert row is not None
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO impact_results VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    [row[0], e.decision_id, e.feature, e.served, e.before, e.after, e.cause]
                    for e in effects
                ],
            )
    return Impact(row[0], considered, effects)
