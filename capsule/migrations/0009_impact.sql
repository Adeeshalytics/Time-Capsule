CREATE TABLE impact_runs (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    change     jsonb NOT NULL,
    considered integer NOT NULL,
    affected   integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE impact_results (
    run_id       uuid NOT NULL REFERENCES impact_runs (id),
    decision_id  uuid NOT NULL REFERENCES decisions (id),
    feature      text NOT NULL,
    served       text,
    before_value text,
    after_value  text,
    cause        text NOT NULL CHECK (cause IN ('late data', 'slow pipeline', 'wrong formula')),
    PRIMARY KEY (run_id, decision_id, feature)
);
CREATE INDEX impact_results_decision ON impact_results (decision_id);
CREATE INDEX facts_batch ON facts (batch_hash);
CREATE INDEX facts_run ON facts (run_id);

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON impact_runs
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON impact_results
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
GRANT SELECT, INSERT ON impact_runs, impact_results TO capsule_app;
