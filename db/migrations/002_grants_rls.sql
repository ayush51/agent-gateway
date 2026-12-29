-- Who may do what. Every role starts with nothing (init.sh revoked PUBLIC).
-- Row-level security enforces "which rows" inside Postgres, so a missing WHERE in
-- application code cannot leak a document.

-- The user a request runs as. Set per transaction with SET LOCAL app.user_id.
CREATE FUNCTION app_user() RETURNS text LANGUAGE sql STABLE AS
$$ SELECT nullif(current_setting('app.user_id', true), '') $$;

GRANT USAGE ON SCHEMA public TO gateway, worker, approver, admin, dashboard_ro;
GRANT EXECUTE ON FUNCTION app_user() TO gateway, worker, approver, admin;

ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks    ENABLE ROW LEVEL SECURITY;
ALTER TABLE tickets   ENABLE ROW LEVEL SECURITY;
ALTER TABLE proposals ENABLE ROW LEVEL SECURITY;
ALTER TABLE ticket_comments ENABLE ROW LEVEL SECURITY;

-- Replies are visible only on tickets the user can see.
CREATE POLICY comment_read ON ticket_comments FOR SELECT TO gateway USING (
    EXISTS (SELECT 1 FROM ticket_acl a JOIN user_roles ur ON ur.role = a.role
            WHERE a.ticket_id = ticket_comments.ticket_id AND ur.user_id = app_user()));
CREATE POLICY comment_approver ON ticket_comments FOR ALL TO approver USING (true) WITH CHECK (true);

-- gateway: sees only rows whose ACL names one of the current user's roles.
CREATE POLICY doc_read ON documents FOR SELECT TO gateway USING (
    EXISTS (SELECT 1 FROM document_acl a JOIN user_roles ur ON ur.role = a.role
            WHERE a.document_id = documents.id AND ur.user_id = app_user()));

CREATE POLICY chunk_read ON chunks FOR SELECT TO gateway USING (
    EXISTS (SELECT 1 FROM document_acl a JOIN user_roles ur ON ur.role = a.role
            WHERE a.document_id = chunks.document_id AND ur.user_id = app_user()));

CREATE POLICY ticket_read ON tickets FOR SELECT TO gateway USING (
    EXISTS (SELECT 1 FROM ticket_acl a JOIN user_roles ur ON ur.role = a.role
            WHERE a.ticket_id = tickets.id AND ur.user_id = app_user()));

CREATE POLICY proposal_read ON proposals FOR SELECT TO gateway USING (requested_by = app_user());
CREATE POLICY proposal_insert ON proposals FOR INSERT TO gateway
    WITH CHECK (requested_by = app_user() AND status = 'pending');

-- worker: writes documents and chunks. approver: decides proposals and edits tickets.
CREATE POLICY doc_worker    ON documents FOR ALL TO worker USING (true) WITH CHECK (true);
CREATE POLICY chunk_worker  ON chunks    FOR ALL TO worker USING (true) WITH CHECK (true);
CREATE POLICY ticket_approver ON tickets FOR ALL TO approver USING (true) WITH CHECK (true);
CREATE POLICY proposal_approver ON proposals FOR ALL TO approver USING (true) WITH CHECK (true);

-- gateway: read-only on content, plus insert-only on audit and proposals.
GRANT SELECT ON documents, chunks, tickets, ticket_comments TO gateway;
GRANT SELECT ON document_acl, ticket_acl, user_roles, users, roles TO gateway;
GRANT SELECT, INSERT ON proposals TO gateway;
GRANT INSERT ON audit_log TO gateway;
GRANT USAGE ON SEQUENCE proposals_id_seq, audit_log_id_seq TO gateway;

-- worker: the ingestion queue and the tables it fills.
GRANT SELECT, UPDATE ON jobs TO worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents, document_acl, chunks TO worker;
GRANT SELECT ON roles TO worker;
GRANT USAGE ON SEQUENCE chunks_id_seq TO worker;
GRANT INSERT ON audit_log TO worker;
GRANT USAGE ON SEQUENCE audit_log_id_seq TO worker;

-- approver: decide proposals, change only status and version on tickets, add replies.
GRANT SELECT, UPDATE (status, decided_by, decided_at) ON proposals TO approver;
GRANT SELECT, UPDATE (status, version) ON tickets TO approver;
GRANT SELECT, INSERT ON ticket_comments TO approver;
GRANT SELECT ON user_roles TO approver;
GRANT INSERT ON audit_log TO approver;
GRANT USAGE ON SEQUENCE ticket_comments_id_seq, audit_log_id_seq TO approver;

-- admin: change who can see what, and nothing else. Every change is audited.
GRANT SELECT, INSERT, UPDATE, DELETE ON user_roles, document_acl, ticket_acl TO admin;
GRANT SELECT ON users, roles, documents, tickets TO admin;
GRANT INSERT ON audit_log TO admin;
GRANT USAGE ON SEQUENCE audit_log_id_seq TO admin;

-- dashboard: read the audit log only.
GRANT SELECT ON audit_log TO dashboard_ro;
