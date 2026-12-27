WITH known AS (
    SELECT * FROM facts_as_of(%(at)s, %(known)s, %(customer)s)
), used AS (
    SELECT fact_id, position, happened_at, value
    FROM known
    WHERE kind = 'transactions'
      AND happened_at > %(at)s::timestamptz - interval '10080 minutes'
)
SELECT (CASE WHEN EXISTS (SELECT 1 FROM known) THEN count(DISTINCT value->>'country') END)::text AS value,
       coalesce(array_agg(fact_id ORDER BY position), '{}') AS fact_ids
FROM used
