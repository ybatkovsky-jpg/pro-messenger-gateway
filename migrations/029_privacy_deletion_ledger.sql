-- Privileged maintenance tooling only; not reachable from the runtime role.
-- The ledger outlives tenant erasure and is exported for restore reapplication.
CREATE TABLE privacy_deletion_ledger (
 id uuid PRIMARY KEY,
 tenant_id uuid NOT NULL,
 request_key uuid NOT NULL UNIQUE,
 reason text NOT NULL CHECK (char_length(reason) BETWEEN 3 AND 200),
 counts jsonb NOT NULL,
 total_rows bigint NOT NULL CHECK (total_rows >= 0),
 executed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 executed_by name NOT NULL DEFAULT session_user
);
ALTER TABLE privacy_deletion_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE privacy_deletion_ledger FORCE ROW LEVEL SECURITY;
CREATE POLICY privacy_ledger_admin ON privacy_deletion_ledger FOR ALL TO PUBLIC
 USING (true) WITH CHECK (true);
REVOKE ALL ON privacy_deletion_ledger FROM PUBLIC, gateway_runtime;
CREATE FUNCTION reject_privacy_ledger_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 RAISE EXCEPTION 'privacy_deletion_ledger is append-only' USING ERRCODE='42501';
END $$;
CREATE TRIGGER privacy_deletion_ledger_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON privacy_deletion_ledger
FOR EACH STATEMENT EXECUTE FUNCTION reject_privacy_ledger_mutation();
