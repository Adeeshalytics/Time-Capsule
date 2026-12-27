-- Names this database in the anchors kept outside it.
CREATE TABLE store_identity (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    id       uuid NOT NULL DEFAULT gen_random_uuid()
);
INSERT INTO store_identity DEFAULT VALUES;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON store_identity
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
GRANT SELECT ON store_identity TO capsule_app;
