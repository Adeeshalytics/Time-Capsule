CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE document_versions (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document      text NOT NULL,
    version       integer NOT NULL CHECK (version >= 1),
    content       text NOT NULL,
    content_hash  text NOT NULL,
    applies_from  timestamptz NOT NULL,
    applies_until timestamptz CHECK (applies_until > applies_from),
    learned_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (document, version)
);

CREATE TABLE passages (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    version_id   uuid NOT NULL REFERENCES document_versions (id),
    number       integer NOT NULL,
    section      text NOT NULL,
    content      text NOT NULL,
    content_hash text NOT NULL,
    words        tsvector NOT NULL
        GENERATED ALWAYS AS (to_tsvector('english', section || ' ' || content)) STORED,
    UNIQUE (version_id, number)
);
CREATE INDEX passages_words ON passages USING gin (words);

-- Kept apart from the text, so a better model can be added without touching what was served.
CREATE TABLE passage_embeddings (
    passage_id uuid NOT NULL REFERENCES passages (id),
    model      text NOT NULL,
    embedding  vector NOT NULL,
    PRIMARY KEY (passage_id, model)
);

-- Every grant and withdrawal is a new row. The latest one for a caller counts.
CREATE TABLE document_grants (
    number   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document text NOT NULL,
    caller   text NOT NULL,
    allowed  boolean NOT NULL,
    set_at   timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX document_grants_latest ON document_grants (caller, document, number DESC);

CREATE TABLE receipt_passages (
    receipt_id uuid NOT NULL REFERENCES receipts (id),
    passage_id uuid NOT NULL REFERENCES passages (id),
    PRIMARY KEY (receipt_id, passage_id)
);
CREATE INDEX receipt_passages_passage ON receipt_passages (passage_id);

DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['document_versions', 'passages', 'passage_embeddings',
        'document_grants', 'receipt_passages']
    LOOP
        EXECUTE format('CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON %I'
            ' FOR EACH STATEMENT EXECUTE FUNCTION refuse_change()', name);
        EXECUTE format('GRANT SELECT, INSERT ON %I TO capsule_app', name);
    END LOOP;
END $$;

ALTER TABLE impact_results DROP CONSTRAINT impact_results_cause_check;
ALTER TABLE impact_results ADD CONSTRAINT impact_results_cause_check
    CHECK (cause IN ('late data', 'slow pipeline', 'wrong formula', 'policy change'));
