-- Tables. Permissions live in their own tables and are read on every request.

CREATE TABLE users (
    id   text PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE roles (name text PRIMARY KEY);

CREATE TABLE user_roles (
    user_id text NOT NULL REFERENCES users ON DELETE CASCADE,
    role    text NOT NULL REFERENCES roles ON DELETE CASCADE,
    PRIMARY KEY (user_id, role)
);

CREATE TABLE documents (
    id             text PRIMARY KEY,
    title          text NOT NULL,
    body           text NOT NULL,
    classification text NOT NULL
        CHECK (classification IN ('public', 'support_kb', 'billing', 'security', 'hr')),
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- No row here means nobody can read the document (deny by default).
CREATE TABLE document_acl (
    document_id text NOT NULL REFERENCES documents ON DELETE CASCADE,
    role        text NOT NULL REFERENCES roles ON DELETE CASCADE,
    PRIMARY KEY (document_id, role)
);

CREATE TABLE chunks (
    id          bigserial PRIMARY KEY,
    document_id text NOT NULL REFERENCES documents ON DELETE CASCADE,
    ord         int  NOT NULL,
    text        text NOT NULL,
    embedding   vector(256) NOT NULL,
    UNIQUE (document_id, ord)
);
CREATE INDEX chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE tickets (
    id      text PRIMARY KEY,
    subject text NOT NULL,
    body    text NOT NULL,
    status  text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'pending', 'resolved')),
    version int  NOT NULL DEFAULT 1
);

CREATE TABLE ticket_acl (
    ticket_id text NOT NULL REFERENCES tickets ON DELETE CASCADE,
    role      text NOT NULL REFERENCES roles ON DELETE CASCADE,
    PRIMARY KEY (ticket_id, role)
);

CREATE TABLE ticket_comments (
    id         bigserial PRIMARY KEY,
    ticket_id  text NOT NULL REFERENCES tickets ON DELETE CASCADE,
    body       text NOT NULL,
    author     text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Risky actions never write directly. They become a proposal that a human decides.
CREATE TABLE proposals (
    id            bigserial PRIMARY KEY,
    ticket_id     text NOT NULL REFERENCES tickets ON DELETE CASCADE,
    ticket_version int NOT NULL,
    kind          text NOT NULL CHECK (kind IN ('set_status', 'add_reply')),
    value         text NOT NULL,
    requested_by  text NOT NULL,
    status        text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
    decided_by    text,
    decided_at    timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Postgres-backed work queue for document ingestion.
CREATE TABLE jobs (
    id         bigserial PRIMARY KEY,
    kind       text  NOT NULL,
    payload    jsonb NOT NULL,
    status     text  NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts   int   NOT NULL DEFAULT 0,
    error      text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_queued_idx ON jobs (id) WHERE status = 'queued';

-- Append-only audit log. user_id has no foreign key so calls from unknown users are logged too.
CREATE TABLE audit_log (
    id          bigserial PRIMARY KEY,
    ts          timestamptz NOT NULL DEFAULT now(),
    user_id     text,
    tool        text NOT NULL,
    allowed     boolean NOT NULL,
    reason      text NOT NULL DEFAULT '',
    latency_ms  real,
    cost_tokens int  NOT NULL DEFAULT 0,
    cost_usd    numeric(12, 6) NOT NULL DEFAULT 0,
    detail      jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX audit_log_ts_idx ON audit_log (ts DESC);

CREATE FUNCTION audit_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END $$;

CREATE TRIGGER audit_no_update_delete BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_is_append_only();
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_is_append_only();
