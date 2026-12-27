-- The server clock can jump back. These clocks never do, so what was stored first also looks first.
CREATE TABLE store_clock (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    at       timestamptz NOT NULL
);
INSERT INTO store_clock (at) VALUES ('-infinity');

-- The current time, never before anything already stored or answered.
CREATE FUNCTION store_now() RETURNS timestamptz
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT greatest(
        clock_timestamp(),
        (SELECT at FROM store_clock),
        (SELECT asked_at FROM history_watermark),
        (SELECT learned_at FROM facts ORDER BY position DESC LIMIT 1)
    )
$$;

-- A new time that everything stored later must follow. Callers hold the ledger's lock.
CREATE FUNCTION tick() RETURNS timestamptz
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    UPDATE store_clock SET at = greatest(store_now(), at + interval '1 microsecond') RETURNING at
$$;

CREATE OR REPLACE FUNCTION place_fact() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    last_fact facts;
    previous  facts;
BEGIN
    PERFORM lock_history();
    SELECT * INTO last_fact FROM facts ORDER BY position DESC LIMIT 1;
    SELECT * INTO previous FROM facts
        WHERE kind = NEW.kind AND source_key = NEW.source_key AND revision < NEW.revision
        ORDER BY revision DESC LIMIT 1;

    NEW.position := coalesce(last_fact.position, 0) + 1;
    NEW.learned_at := greatest(
        clock_timestamp(),
        last_fact.learned_at + interval '1 microsecond',
        (SELECT asked_at FROM history_watermark) + interval '1 microsecond',
        (SELECT at FROM store_clock) + interval '1 microsecond'
    );
    NEW.replaces := previous.fact_id;
    NEW.reason := CASE
        WHEN NEW.reason = 'withdrawn' THEN 'withdrawn'
        WHEN NEW.revision > 1 THEN 'corrected'
        WHEN NEW.learned_at - NEW.happened_at > interval '5 minutes' THEN 'late'
        ELSE 'new'
    END;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION position_at(moment timestamptz) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM lock_history();
    IF moment > store_now() THEN
        RAISE EXCEPTION 'cannot look up a future moment: %', moment
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    UPDATE history_watermark SET asked_at = moment WHERE asked_at < moment;
    RETURN coalesce(
        (SELECT position FROM facts WHERE learned_at <= moment ORDER BY learned_at DESC LIMIT 1), 0
    );
END $$;

ALTER TABLE document_versions ALTER COLUMN learned_at SET DEFAULT tick();
ALTER TABLE feature_values ALTER COLUMN calculated_at SET DEFAULT store_now();
ALTER TABLE feature_loads ALTER COLUMN loaded_at SET DEFAULT store_now();
