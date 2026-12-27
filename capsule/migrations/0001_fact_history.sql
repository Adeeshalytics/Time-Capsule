CREATE TABLE facts (
    position    bigint PRIMARY KEY,
    fact_id     uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    kind        text NOT NULL,
    source_key  text NOT NULL,
    revision    integer NOT NULL CHECK (revision >= 1),
    customer_id text NOT NULL,
    value       jsonb NOT NULL,
    happened_at timestamptz NOT NULL,
    learned_at  timestamptz NOT NULL,
    replaces    uuid REFERENCES facts (fact_id),
    reason      text NOT NULL CHECK (reason IN ('new', 'late', 'corrected', 'withdrawn')),
    batch_hash  text NOT NULL,
    run_id      uuid NOT NULL,
    UNIQUE (kind, source_key, revision)
);
CREATE INDEX facts_customer ON facts (customer_id, kind, happened_at);
CREATE UNIQUE INDEX facts_learned ON facts (learned_at);

CREATE TABLE fact_links (
    link           bigint PRIMARY KEY,
    first_position bigint NOT NULL UNIQUE,
    last_position  bigint NOT NULL UNIQUE,
    facts_hash     text NOT NULL,
    previous_hash  text NOT NULL,
    hash           text NOT NULL UNIQUE,
    key_id         text NOT NULL,
    signature      bytea NOT NULL,
    CHECK (first_position <= last_position)
);

-- The latest moment anyone has asked about. New facts are always learned after it,
-- so an answer already given stays true even if the server clock moves backwards.
CREATE TABLE history_watermark (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    asked_at timestamptz NOT NULL
);
INSERT INTO history_watermark (asked_at) VALUES ('-infinity');

CREATE FUNCTION lock_history() RETURNS void
LANGUAGE sql AS $$ SELECT pg_advisory_xact_lock(7203114, 1) $$;

-- The database alone decides order, learned time and reason. Values sent by the caller are ignored.
CREATE FUNCTION place_fact() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    last_fact facts;
    previous  facts;
    asked     timestamptz;
BEGIN
    PERFORM lock_history();
    SELECT * INTO last_fact FROM facts ORDER BY position DESC LIMIT 1;
    SELECT asked_at INTO asked FROM history_watermark;
    SELECT * INTO previous FROM facts
        WHERE kind = NEW.kind AND source_key = NEW.source_key AND revision < NEW.revision
        ORDER BY revision DESC LIMIT 1;

    NEW.position := coalesce(last_fact.position, 0) + 1;
    NEW.learned_at := greatest(
        clock_timestamp(),
        last_fact.learned_at + interval '1 microsecond',
        asked + interval '1 microsecond'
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
CREATE TRIGGER place_fact BEFORE INSERT ON facts FOR EACH ROW EXECUTE FUNCTION place_fact();

CREATE FUNCTION refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON facts
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON fact_links
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();

-- Waits for unfinished writes, then returns the last position learned by `moment`.
CREATE FUNCTION position_at(moment timestamptz) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM lock_history();
    IF moment > greatest(
        clock_timestamp(),
        (SELECT asked_at FROM history_watermark),
        (SELECT max(learned_at) FROM facts)
    ) THEN
        RAISE EXCEPTION 'cannot look up a future moment: %', moment
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    UPDATE history_watermark SET asked_at = moment WHERE asked_at < moment;
    RETURN coalesce(
        (SELECT position FROM facts WHERE learned_at <= moment ORDER BY learned_at DESC LIMIT 1), 0
    );
END $$;

-- The newest known revision wins before any other filter is applied, so a correction that moves
-- a fact in time or to another customer also removes it from where it used to be.
CREATE FUNCTION facts_as_of(
    happened_before timestamptz, known_up_to bigint, for_customer text DEFAULT NULL
) RETURNS SETOF facts
LANGUAGE sql STABLE AS $$
    SELECT f.* FROM facts f
    WHERE f.position <= known_up_to
      AND f.happened_at <= happened_before
      AND f.reason <> 'withdrawn'
      AND (for_customer IS NULL OR f.customer_id = for_customer)
      AND NOT EXISTS (
          SELECT 1 FROM facts newer
          WHERE newer.kind = f.kind AND newer.source_key = f.source_key
            AND newer.revision > f.revision AND newer.position <= known_up_to
      )
    ORDER BY f.happened_at, f.position
$$;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'capsule_app') THEN
        CREATE ROLE capsule_app NOLOGIN;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$;
GRANT SELECT, INSERT ON facts, fact_links TO capsule_app;
