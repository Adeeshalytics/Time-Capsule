-- Receipts and decisions share one signed chain. The body is what was signed.
CREATE TABLE ledger (
    number        bigint PRIMARY KEY,
    id            uuid NOT NULL UNIQUE,
    kind          text NOT NULL CHECK (kind IN ('receipt', 'decision')),
    body          jsonb NOT NULL,
    previous_hash text NOT NULL,
    hash          text NOT NULL UNIQUE,
    key_id        text NOT NULL,
    signature     bytea NOT NULL
);

CREATE TABLE receipts (
    id           uuid PRIMARY KEY REFERENCES ledger (id),
    case_id      text NOT NULL,
    step         text NOT NULL,
    customer_id  text NOT NULL,
    caller       text NOT NULL,
    context_hash text NOT NULL,
    served_at    timestamptz NOT NULL
);
CREATE INDEX receipts_case ON receipts (case_id);

CREATE TABLE receipt_items (
    receipt_id      uuid NOT NULL REFERENCES receipts (id),
    name            text NOT NULL,
    status          text NOT NULL CHECK (status IN ('served', 'missing', 'too_old', 'hidden')),
    value_id        uuid REFERENCES feature_values (id),
    definition_hash text REFERENCES feature_definitions (hash),
    PRIMARY KEY (receipt_id, name)
);
CREATE INDEX receipt_items_value ON receipt_items (value_id);
CREATE INDEX receipt_items_definition ON receipt_items (definition_hash);

CREATE TABLE decisions (
    id          uuid PRIMARY KEY REFERENCES ledger (id),
    case_id     text NOT NULL,
    customer_id text NOT NULL,
    caller      text NOT NULL,
    outcome     text NOT NULL,
    decided_at  timestamptz NOT NULL
);
CREATE INDEX decisions_case ON decisions (case_id, decided_at DESC);
CREATE INDEX decisions_customer ON decisions (customer_id, decided_at);

CREATE TABLE decision_receipts (
    decision_id uuid NOT NULL REFERENCES decisions (id),
    receipt_id  uuid NOT NULL REFERENCES receipts (id),
    PRIMARY KEY (decision_id, receipt_id)
);
CREATE INDEX decision_receipts_receipt ON decision_receipts (receipt_id);

DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY
        ARRAY['ledger', 'receipts', 'receipt_items', 'decisions', 'decision_receipts']
    LOOP
        EXECUTE format('CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON %I'
            ' FOR EACH STATEMENT EXECUTE FUNCTION refuse_change()', name);
        EXECUTE format('GRANT SELECT, INSERT ON %I TO capsule_app', name);
    END LOOP;
END $$;

CREATE TABLE idempotency (
    caller       text NOT NULL,
    key          text NOT NULL,
    request_hash text NOT NULL,
    status       integer,
    response     jsonb,
    created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (caller, key)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency TO capsule_app;
