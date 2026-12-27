CREATE TABLE subscriptions (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    caller     text NOT NULL,
    url        text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ended_at   timestamptz
);
CREATE UNIQUE INDEX subscriptions_active ON subscriptions (caller, url) WHERE ended_at IS NULL;

CREATE TABLE notices (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subscription_id uuid NOT NULL REFERENCES subscriptions (id),
    body            jsonb NOT NULL,
    status          text NOT NULL DEFAULT 'waiting'
                    CHECK (status IN ('waiting', 'delivered', 'dead', 'ended')),
    attempts        integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_error      text,
    created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    delivered_at    timestamptz
);
CREATE INDEX notices_waiting ON notices (next_attempt_at) WHERE status = 'waiting';
CREATE INDEX notices_dead ON notices (created_at) WHERE status = 'dead';

GRANT SELECT, INSERT ON subscriptions, notices TO capsule_app;
GRANT UPDATE (ended_at) ON subscriptions TO capsule_app;
GRANT UPDATE (status, attempts, next_attempt_at, last_error, delivered_at) ON notices TO capsule_app;
