WITH used AS (
    SELECT fact_id, position, happened_at, value
    FROM facts_as_of(%(at)s, %(known)s, %(customer)s)
    WHERE kind = 'transactions'
      AND happened_at > %(at)s::timestamptz - interval '43200 minutes'
)
SELECT (round(avg((value->>'amount_lkr')::numeric), 2))::text AS value,
       coalesce(array_agg(fact_id ORDER BY position), '{}') AS fact_ids
FROM used
