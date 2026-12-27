CREATE TABLE replays (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    impact_run_id uuid NOT NULL REFERENCES impact_runs (id),
    decision_id   uuid NOT NULL REFERENCES decisions (id),
    result        text NOT NULL CHECK (result IN ('same', 'changed', 'inconclusive')),
    detail        text NOT NULL,
    original      text NOT NULL,
    control       text[] NOT NULL,
    corrected     text[] NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX replays_decision ON replays (decision_id);

CREATE TABLE reviews (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    replay_id   uuid NOT NULL UNIQUE REFERENCES replays (id),
    decision_id uuid NOT NULL REFERENCES decisions (id),
    opened_at   timestamptz NOT NULL DEFAULT clock_timestamp()
);

ALTER TABLE ledger DROP CONSTRAINT ledger_kind_check;
ALTER TABLE ledger ADD CONSTRAINT ledger_kind_check
    CHECK (kind IN ('receipt', 'decision', 'past_reading', 'review'));

CREATE TABLE review_outcomes (
    id          uuid PRIMARY KEY REFERENCES ledger (id),
    review_id   uuid NOT NULL UNIQUE REFERENCES reviews (id),
    resolution  text NOT NULL CHECK (resolution IN ('accepted', 'reopened')),
    resolved_by text NOT NULL,
    resolved_at timestamptz NOT NULL
);

DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['replays', 'reviews', 'review_outcomes'] LOOP
        EXECUTE format('CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON %I'
            ' FOR EACH STATEMENT EXECUTE FUNCTION refuse_change()', name);
        EXECUTE format('GRANT SELECT, INSERT ON %I TO capsule_app', name);
    END LOOP;
END $$;

CREATE TABLE jobs (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind         text NOT NULL,
    request      jsonb NOT NULL,
    requested_by text NOT NULL,
    status       text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'done', 'failed')),
    attempts     integer NOT NULL DEFAULT 0,
    result       jsonb,
    created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at  timestamptz
);
CREATE INDEX jobs_queued ON jobs (created_at) WHERE status = 'queued';
GRANT SELECT, INSERT, UPDATE ON jobs TO capsule_app;
