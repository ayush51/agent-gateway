-- Failed sign-ins, so the issuer can lock a username after repeated wrong passwords.
-- Kept in the database, not in memory, so the count survives restarts and is shared by every
-- issuer process. The key is the username as typed, whether or not such a user exists, so a
-- lockout does not reveal which usernames are real.

CREATE TABLE login_failures (
    username text NOT NULL,
    ts       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX login_failures_username_ts ON login_failures (username, ts);

GRANT SELECT, INSERT, DELETE ON login_failures TO issuer;
