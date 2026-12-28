CREATE TABLE verifications (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    problems   integer NOT NULL
);
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON verifications
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
GRANT SELECT, INSERT ON verifications TO capsule_app;

GRANT SELECT ON migrations TO capsule_app;

CREATE INDEX feature_values_newest ON feature_values (feature, happened_before DESC);
