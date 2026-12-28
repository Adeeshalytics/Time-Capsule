"""Turning facts into feature values, with a record of exactly what each value was made from."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from capsule.database import Connection
from capsule.definitions import Context
from capsule.definitions.lock import feature_hash
from capsule.definitions.sql import KNOWN_FACTS, feature_sql
from capsule.history import position_at

_FACTS_WITHOUT = (
    "facts_without(%(at)s, %(known)s, %(customer)s, %(absent)s::bigint[], %(unseen)s::bigint[])"
)


@dataclass(frozen=True)
class Calculated:
    value: str | None
    """The value as text, or None when there was nothing to calculate it from."""
    fact_ids: list[UUID]


@dataclass(frozen=True)
class FeatureValue:
    id: UUID
    feature: str
    definition_hash: str
    customer_id: str
    value: str | None
    happened_before: datetime
    known_up_to: int
    calculated_at: datetime


def register(connection: Connection, context: Context) -> dict[str, str]:
    """Store the context's feature definitions and return their hashes by feature name."""
    hashes = {name: feature_hash(name, f) for name, f in context.features.items()}
    for name, feature in context.features.items():
        connection.execute(
            "INSERT INTO feature_definitions (hash, name, version, definition, query)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            [
                hashes[name],
                name,
                feature.version,
                Jsonb(feature.model_dump(mode="json", by_alias=True)),
                feature_sql(feature),
            ],
        )
    return hashes


def recalculate(
    connection: Connection,
    definition_hash: str,
    customer_id: str,
    happened_before: datetime,
    known_up_to: int,
    *,
    absent: Collection[int] = (),
    unseen: Collection[int] = (),
) -> Calculated:
    """What a definition gives for one customer at any two cut-offs. Stores nothing.

    It can also leave out facts by position: `absent` ones as if they had never arrived, `unseen`
    ones as if they had arrived but happened later.
    """
    found = connection.execute(
        "SELECT query FROM feature_definitions WHERE hash = %s", [definition_hash]
    ).fetchone()
    if found is None:
        raise KeyError(definition_hash)
    query, values = (
        found[0],
        {"at": happened_before, "known": known_up_to, "customer": customer_id},
    )
    if absent or unseen:
        assert query.count(KNOWN_FACTS) == 1
        query = query.replace(KNOWN_FACTS, _FACTS_WITHOUT)
        values |= {"absent": list(absent), "unseen": list(unseen)}
    row = connection.execute(query, values).fetchone()
    assert row is not None
    return Calculated(row[0], row[1])


def rebuild(connection: Connection, value: FeatureValue) -> Calculated:
    """Calculate a stored value again at its own cut-offs. The result must match it."""
    return recalculate(
        connection,
        value.definition_hash,
        value.customer_id,
        value.happened_before,
        value.known_up_to,
    )


def calculate(
    connection: Connection,
    hashes: dict[str, str],
    customers: Iterable[str],
    happened_before: datetime,
    known_up_to: int,
) -> list[FeatureValue]:
    """Calculate and store every feature for these customers."""
    stored: list[FeatureValue] = []
    with connection.transaction(), connection.cursor(row_factory=class_row(FeatureValue)) as cursor:
        for customer_id in customers:
            for feature, definition_hash in hashes.items():
                result = recalculate(
                    connection, definition_hash, customer_id, happened_before, known_up_to
                )
                value = cursor.execute(
                    "INSERT INTO feature_values (feature, definition_hash, customer_id, value,"
                    " happened_before, known_up_to) VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
                    [
                        feature,
                        definition_hash,
                        customer_id,
                        result.value,
                        happened_before,
                        known_up_to,
                    ],
                ).fetchone()
                assert value is not None
                connection.execute(
                    "INSERT INTO feature_inputs SELECT %s, unnest(%s::uuid[])",
                    [value.id, result.fact_ids],
                )
                stored.append(value)
    return stored


def refresh(connection: Connection, context: Context) -> list[FeatureValue]:
    """Recalculate for customers with new facts, and for those whose values are ageing."""
    hashes = register(connection, context)
    clock = connection.execute("SELECT store_now()").fetchone()
    assert clock is not None
    now: datetime = clock[0]
    known = position_at(connection, now)
    with connection.transaction():
        # Locking the progress row keeps two refreshes from running at once.
        progress = connection.execute("SELECT known_up_to FROM feature_progress FOR UPDATE")
        done = progress.fetchone()
        assert done is not None
        customers = _changed(connection, done[0], known) | _ageing(connection, context, hashes, now)
        values = calculate(connection, hashes, sorted(customers), now, known)
        connection.execute(
            "UPDATE feature_progress SET known_up_to = greatest(known_up_to, %s)", [known]
        )
    return values


def newest(
    connection: Connection, customer_id: str, definition_hashes: Collection[str]
) -> dict[str, FeatureValue]:
    """The latest stored value of each definition, by feature name."""
    with connection.cursor(row_factory=class_row(FeatureValue)) as cursor:
        rows = cursor.execute(
            "SELECT DISTINCT ON (definition_hash) * FROM feature_values"
            " WHERE customer_id = %s AND definition_hash = ANY(%s)"
            " ORDER BY definition_hash, known_up_to DESC, happened_before DESC",
            [customer_id, list(definition_hashes)],
        )
        return {value.feature: value for value in rows}


def _changed(connection: Connection, after: int, up_to: int) -> set[str]:
    """Customers with new facts, including one a corrected fact was taken away from."""
    rows = connection.execute(
        "SELECT DISTINCT version.customer_id FROM facts added"
        " JOIN facts version USING (kind, source_key)"
        " WHERE added.position > %s AND added.position <= %s",
        [after, up_to],
    )
    return {row[0] for row in rows}


def _ageing(
    connection: Connection, context: Context, hashes: dict[str, str], now: datetime
) -> set[str]:
    """Customers with a value past a third of its allowed age, or with no value at all."""
    customers: set[str] = set()
    for name, feature in context.features.items():
        rows = connection.execute(
            "SELECT customer_id FROM (SELECT DISTINCT customer_id FROM facts) AS known"
            " WHERE NOT EXISTS (SELECT 1 FROM feature_values v"
            "  WHERE v.customer_id = known.customer_id AND v.definition_hash = %s"
            "  AND v.happened_before > %s)",
            [hashes[name], now - feature.max_age / 3],
        )
        customers |= {row[0] for row in rows}
    return customers
