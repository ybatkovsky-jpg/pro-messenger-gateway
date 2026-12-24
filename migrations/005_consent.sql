CREATE TABLE consent (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 account_id uuid NOT NULL,
 provider text NOT NULL,
 external_subject_id text NOT NULL CHECK (length(external_subject_id) BETWEEN 1 AND 512),
 scope text NOT NULL CHECK (scope IN ('marketing','service_updates')),
 source text NOT NULL CHECK (source IN ('explicit_opt_in','written','import_verified')),
 granted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 revoked_at timestamptz CHECK (revoked_at>=granted_at),
 PRIMARY KEY (tenant_id,id),
 FOREIGN KEY (tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider)
);
CREATE UNIQUE INDEX consent_active_unique ON consent(tenant_id,account_id,provider,external_subject_id,scope) WHERE revoked_at IS NULL;
ALTER TABLE consent ENABLE ROW LEVEL SECURITY;
ALTER TABLE consent FORCE ROW LEVEL SECURITY;
CREATE POLICY consent_scope ON consent TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT ON consent TO gateway_runtime;
GRANT UPDATE(revoked_at) ON consent TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON consent FROM gateway_runtime;
CREATE FUNCTION consent_revoke_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL THEN
  RAISE EXCEPTION 'consent history immutable';
 END IF;
 RETURN NEW;
END;
$$;
CREATE TRIGGER consent_revoke_only BEFORE UPDATE ON consent FOR EACH ROW EXECUTE FUNCTION consent_revoke_only();
ALTER TABLE audit_event DROP CONSTRAINT audit_event_action_check;
ALTER TABLE audit_event ADD CONSTRAINT audit_event_action_check CHECK (action IN ('credential.store','credential.rotate','credential.read','queue.receive','queue.process','message.send','account.manage','consent.grant','consent.revoke'));
