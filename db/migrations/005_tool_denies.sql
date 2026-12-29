-- Deny rules, with a rollout mode. A deny always beats a grant.
--   shadow  : the call still succeeds, but the audit log records that it would have been denied
--   enforce : the call is denied
-- This lets a new restriction run in log-only mode first, so you can see who it would affect.
CREATE TABLE tool_denies (
    id         bigserial PRIMARY KEY,
    role       text NOT NULL REFERENCES roles ON DELETE CASCADE,
    tool       text NOT NULL,
    mode       text NOT NULL CHECK (mode IN ('shadow', 'enforce')),
    note       text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (role, tool)
);

GRANT SELECT ON tool_denies TO gateway;
GRANT SELECT, INSERT, UPDATE, DELETE ON tool_denies TO admin;
GRANT USAGE ON SEQUENCE tool_denies_id_seq TO admin;
