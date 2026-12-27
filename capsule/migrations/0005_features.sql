-- Kept forever, because receipts refer to old definitions.
CREATE TABLE feature_definitions (
    hash          text PRIMARY KEY,
    name          text NOT NULL,
    version       integer NOT NULL,
    definition    jsonb NOT NULL,
    query         text NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE feature_values (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    feature         text NOT NULL,
    definition_hash text NOT NULL REFERENCES feature_definitions (hash),
    customer_id     text NOT NULL,
    value           text,
    happened_before timestamptz NOT NULL,
    known_up_to     bigint NOT NULL,
    calculated_at   timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX feature_values_latest
    ON feature_values (customer_id, definition_hash, known_up_to DESC, happened_before DESC);

CREATE TABLE feature_inputs (
    value_id uuid NOT NULL REFERENCES feature_values (id),
    fact_id  uuid NOT NULL REFERENCES facts (fact_id),
    PRIMARY KEY (value_id, fact_id)
);
CREATE INDEX feature_inputs_fact ON feature_inputs (fact_id);

-- When each value became available to agents, which is later than when it was calculated.
CREATE TABLE feature_loads (
    value_id  uuid PRIMARY KEY REFERENCES feature_values (id),
    loaded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE feature_progress (
    only_row    boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    known_up_to bigint NOT NULL
);
INSERT INTO feature_progress (known_up_to) VALUES (0);

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON feature_definitions
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON feature_values
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON feature_inputs
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();

GRANT SELECT, INSERT ON feature_definitions, feature_values, feature_inputs, feature_loads
    TO capsule_app;
GRANT SELECT, UPDATE ON feature_progress TO capsule_app;
