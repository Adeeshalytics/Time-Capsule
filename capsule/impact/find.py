"""Finding past decisions that a late fact, a correction or a wrong formula affects."""

from collections.abc import Iterable, Iterator, Sequence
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
    """The fact was not in the store when the decision was made."""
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
    """The value at the decision time without the change."""
    after: str | None
    """The value at the decision time with the change."""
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
    """One value a decision was based on."""

    decision_id: UUID
    case_id: str
    customer_id: str
    decided_at: datetime
    feature: str
    definition_hash: str
    served: str | None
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
    moved record. Guessing which ones matter from the feature's window would miss some: a sighting
    from days ago can turn a new phone into an old one.
    """
    if not positions:
        raise UnknownChange("no facts")
    ranges = list(_ranges(positions))
    uses = _uses_of_facts(connection, positions)
    effects = []
    for use in uses:
        effect = _effect_of_facts(connection, use, ranges)
        if effect is not None:
            effects.append(effect)
    return _save(connection, {"positions": [list(r) for r in ranges]}, uses, effects)


def of_formula(connection: Connection, wrong_hash: str, right_hash: str) -> Impact:
    """Decisions whose values differ when a corrected definition replaces the one they used."""
    uses = _uses_of_definition(connection, wrong_hash)
    effects = []
    for use in uses:
        known = position_at(connection, use.decided_at)
        at = (use.customer_id, use.decided_at, known)
        before = recalculate(connection, wrong_hash, *at).value
        after = recalculate(connection, right_hash, *at).value
        if before != after:
            effects.append(_effect(use, before, after, Cause.WRONG_FORMULA))
    return _save(connection, {"wrong": wrong_hash, "right": right_hash}, uses, effects)


def of_policy(connection: Connection, document: str) -> Impact:
    """Decisions that were shown another version than the one that applied, as we know today."""
    rows = connection.execute(
        """
        SELECT DISTINCT d.id, d.case_id, d.customer_id, d.decided_at, shown.version AS shown,
            (SELECT v.version FROM document_versions v
             WHERE v.document = %(document)s AND v.applies_from <= d.decided_at
             ORDER BY v.applies_from DESC, v.version DESC LIMIT 1) AS applied
        FROM decisions d
        JOIN decision_receipts r ON r.decision_id = d.id
        JOIN receipt_passages rp ON rp.receipt_id = r.receipt_id
        JOIN passages p ON p.id = rp.passage_id
        JOIN document_versions shown ON shown.id = p.version_id
        WHERE shown.document = %(document)s
        ORDER BY d.decided_at, d.id
        """,
        {"document": document},
    ).fetchall()
    name = f"{POLICY}{document}"
    uses = [_Use(row[0], row[1], row[2], row[3], name, "", str(row[4]), 0) for row in rows]
    effects = [
        _effect(use, use.served, str(row[5]), Cause.POLICY_CHANGE)
        for use, row in zip(uses, rows, strict=True)
        if row[4] != row[5]
    ]
    return _save(connection, {"policy": document}, uses, effects)


def _effect_of_facts(
    connection: Connection, use: _Use, ranges: Iterable[tuple[int, int]]
) -> Effect | None:
    known_then = position_at(connection, use.decided_at)
    found: Effect | None = None
    for first, last in ranges:
        # Facts already in the value served changed nothing for this decision.
        start = max(first - 1, use.known_up_to)
        for low, high, cause in [
            (start, min(last, known_then), Cause.SLOW_PIPELINE),
            (max(start, known_then), last, Cause.LATE_DATA),
        ]:
            if low >= high:
                continue
            before, after = (
                recalculate(
                    connection, use.definition_hash, use.customer_id, use.decided_at, position
                ).value
                for position in (low, high)
            )
            if before != after:
                found = _effect(use, found.before if found else before, after, cause)
    return found


def _effect(use: _Use, before: str | None, after: str | None, cause: Cause) -> Effect:
    return Effect(use.decision_id, use.case_id, use.feature, use.served, before, after, cause)


def _ranges(positions: Iterable[int]) -> Iterator[tuple[int, int]]:
    """Runs of neighbouring positions, so facts from anyone else in between are left out."""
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
       d.id AS decision_id, d.case_id, d.customer_id, d.decided_at,
       i.name AS feature, i.definition_hash,
       CASE WHEN i.status = 'served' THEN v.value END AS served,
       coalesce(v.known_up_to, 0) AS known_up_to
FROM decisions d
JOIN decision_receipts r ON r.decision_id = d.id
JOIN ledger l ON l.id = r.receipt_id
JOIN receipt_items i ON i.receipt_id = r.receipt_id
JOIN feature_definitions f ON f.hash = i.definition_hash
LEFT JOIN feature_values v ON v.id = i.value_id
WHERE {}
-- When a value was served twice, the agent decided on the last one.
ORDER BY d.decided_at, d.id, i.name, l.number DESC
"""


def _uses_of_facts(connection: Connection, positions: Sequence[int]) -> list[_Use]:
    touched = """(d.customer_id, f.definition->>'from') IN (
        SELECT version.customer_id, version.kind
        FROM facts changed JOIN facts version USING (kind, source_key)
        WHERE changed.position = ANY(%s)
    )"""
    with connection.cursor(row_factory=class_row(_Use)) as cursor:
        return cursor.execute(_USES.format(touched).encode(), [list(positions)]).fetchall()


def _uses_of_definition(connection: Connection, definition_hash: str) -> list[_Use]:
    with connection.cursor(row_factory=class_row(_Use)) as cursor:
        return cursor.execute(
            _USES.format("i.definition_hash = %s").encode(), [definition_hash]
        ).fetchall()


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
