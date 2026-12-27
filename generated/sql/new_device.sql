WITH known AS (
    SELECT * FROM facts_as_of(%(at)s, %(known)s, %(customer)s)
), used AS (
    SELECT fact_id, position, happened_at, value
    FROM known
    WHERE kind = 'devices'
)
SELECT ((SELECT bool_or(first_seen > %(at)s::timestamptz - interval '1440 minutes') FROM (SELECT min(happened_at) AS first_seen FROM used GROUP BY value->>'device_id') AS seen))::text AS value,
       coalesce(array_agg(fact_id ORDER BY position), '{}') AS fact_ids
FROM used
