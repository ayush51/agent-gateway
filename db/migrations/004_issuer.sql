-- Who may sign in, and which applications may ask for tokens on their behalf.

CREATE TABLE credentials (
    user_id       text PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    password_hash text NOT NULL
);

-- An OAuth client is an application (the support agent, the approver tool), not a person.
-- allowed_scopes caps what that application can ever be given, whatever a user wants.
CREATE TABLE oauth_clients (
    client_id      text PRIMARY KEY,
    secret_hash    text NOT NULL,
    allowed_scopes text[] NOT NULL
);

-- The issuer reads credentials and clients, and records what it issued. It cannot read content.
GRANT USAGE ON SCHEMA public TO issuer;
GRANT SELECT ON credentials, oauth_clients, users TO issuer;
GRANT INSERT ON audit_log TO issuer;
GRANT USAGE ON SEQUENCE audit_log_id_seq TO issuer;
