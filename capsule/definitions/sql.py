"""The one query behind each feature, used for live, past and corrected values alike."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from capsule.definitions.models import Feature


KNOWN_FACTS = "facts_as_of(%(at)s, %(known)s, %(customer)s)"
"""Where every query gets its facts, so a comparison can take some of them away."""

_ZERO_IF_KNOWN = "CASE WHEN EXISTS (SELECT 1 FROM known) THEN {} END"


def feature_sql(feature: Feature) -> str:
    """A query taking `at`, `known` and `customer`, giving `value` as text and `fact_ids`.

    The value is NULL when there is nothing to calculate it from. A count of zero is only given for
    a customer the store knows something about. Names are safe to place in the
    text because the definition only allows lower-case letters, digits and underscores.
    """
    minutes = int(feature.window.total_seconds()) // 60
    opens = f"%(at)s::timestamptz - interval '{minutes} minutes'"
    within = "" if feature.reads_all_history else f"\n      AND happened_at > {opens}"
    column = f"value->>'{feature.column}'"
    match feature.compute:
        case "count":
            value = _ZERO_IF_KNOWN.format("count(*)")
        case "avg":
            value = f"round(avg(({column})::numeric), 2)"
        case "count_distinct":
            value = _ZERO_IF_KNOWN.format(f"count(DISTINCT {column})")
        case "first_seen_within":
            value = (
                f"(SELECT bool_or(first_seen > {opens}) FROM"
                f" (SELECT min(happened_at) AS first_seen FROM used GROUP BY {column}) AS seen)"
            )
    return f"""\
WITH known AS (
    SELECT * FROM {KNOWN_FACTS}
), used AS (
    SELECT fact_id, position, happened_at, value
    FROM known
    WHERE kind = '{feature.source}'{within}
)
SELECT ({value})::text AS value,
       coalesce(array_agg(fact_id ORDER BY position), '{{}}') AS fact_ids
FROM used
"""
