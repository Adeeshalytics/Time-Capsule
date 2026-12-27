CREATE TABLE batches (
    batch_hash  text NOT NULL,
    run_id      uuid NOT NULL,
    source      text NOT NULL,
    received    integer NOT NULL,
    added       integer NOT NULL,
    repeated    integer NOT NULL,
    held        integer NOT NULL,
    stored_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (batch_hash, run_id)
);

CREATE TABLE quarantine (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,
    origin      text NOT NULL UNIQUE,
    batch_hash  text,
    failed      text NOT NULL,
    detail      text NOT NULL,
    record      jsonb,
    held_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    status      text NOT NULL DEFAULT 'held' CHECK (status IN ('held', 'released', 'rejected')),
    resolved_by text,
    resolved_at timestamptz,
    note        text,
    CHECK ((status = 'held') = (resolved_at IS NULL)),
    CHECK ((status = 'held') = (resolved_by IS NULL))
);
CREATE INDEX quarantine_open ON quarantine (held_at) WHERE status = 'held';

CREATE TABLE ingested_files (
    name      text NOT NULL,
    version   text NOT NULL,
    stored_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (name, version)
);

GRANT SELECT, INSERT ON batches, ingested_files TO capsule_app;
GRANT SELECT, INSERT ON quarantine TO capsule_app;
GRANT UPDATE (status, resolved_by, resolved_at, note) ON quarantine TO capsule_app;
