CREATE TABLE customer_keys (
    customer_id  text PRIMARY KEY,
    wrapped_key  bytea,
    created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    destroyed_at timestamptz,
    CHECK ((wrapped_key IS NULL) = (destroyed_at IS NOT NULL))
);

-- A destroyed key can never come back, and the proof that it was destroyed cannot be removed.
CREATE FUNCTION keep_key_destroyed() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.destroyed_at IS NOT NULL OR NEW.destroyed_at IS NULL
       OR NEW.customer_id <> OLD.customer_id THEN
        RAISE EXCEPTION 'customer keys can only be created or destroyed'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER keep_key_destroyed BEFORE UPDATE OR DELETE ON customer_keys
    FOR EACH ROW EXECUTE FUNCTION keep_key_destroyed();

GRANT SELECT, INSERT, UPDATE ON customer_keys TO capsule_app;
