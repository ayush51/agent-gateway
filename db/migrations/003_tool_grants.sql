-- Which roles may call which tools. No row means denied.
CREATE TABLE tool_grants (
    role text NOT NULL REFERENCES roles ON DELETE CASCADE,
    tool text NOT NULL,
    PRIMARY KEY (role, tool)
);

GRANT SELECT ON tool_grants TO gateway;
GRANT SELECT, INSERT, UPDATE, DELETE ON tool_grants TO admin;
