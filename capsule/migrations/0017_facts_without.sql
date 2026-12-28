-- What facts_as_of would give if some facts were not there. Those in `absent` had never arrived, so
-- the revision before them still counts. Those in `unseen` had, but happened too late to be used.
CREATE FUNCTION facts_without(
    happened_before timestamptz, known_up_to bigint, for_customer text,
    absent bigint[], unseen bigint[]
) RETURNS SETOF facts
LANGUAGE sql STABLE AS $$
    SELECT f.* FROM facts f
    WHERE f.position <= known_up_to
      AND f.position <> ALL (absent)
      AND f.position <> ALL (unseen)
      AND f.happened_at <= happened_before
      AND f.reason <> 'withdrawn'
      AND f.customer_id = for_customer
      AND NOT EXISTS (
          SELECT 1 FROM facts newer
          WHERE newer.kind = f.kind AND newer.source_key = f.source_key
            AND newer.revision > f.revision AND newer.position <= known_up_to
            AND newer.position <> ALL (absent)
      )
    ORDER BY f.happened_at, f.position
$$;
