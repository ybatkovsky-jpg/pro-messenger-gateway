CREATE TABLE encrypted_credential (
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 provider text NOT NULL,
 key_version integer NOT NULL CHECK (key_version>0),
 nonce bytea NOT NULL CHECK (octet_length(nonce)=12),
 ciphertext bytea NOT NULL CHECK (octet_length(ciphertext)>=16),
 PRIMARY KEY (tenant_id,account_id,provider),
 FOREIGN KEY (tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider)
);
CREATE TABLE audit_event (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 actor_id uuid NOT NULL,
 action text NOT NULL CHECK (action IN ('credential.store','credential.rotate','credential.read','queue.receive','queue.process','message.send','account.manage')),
 target_id uuid NOT NULL,
 result text NOT NULL CHECK (result IN ('success','denied','failed')),
 request_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (tenant_id,id),
 FOREIGN KEY (tenant_id,actor_id) REFERENCES membership(tenant_id,user_id)
);
ALTER TABLE encrypted_credential ENABLE ROW LEVEL SECURITY;
ALTER TABLE encrypted_credential FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON encrypted_credential TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON encrypted_credential TO gateway_runtime;
ALTER TABLE audit_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_event FORCE ROW LEVEL SECURITY;
CREATE POLICY audit_read ON audit_event FOR SELECT TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
CREATE POLICY audit_insert ON audit_event FOR INSERT TO gateway_runtime WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid AND actor_id=NULLIF(current_setting('gateway.user_id',true),'')::uuid);
GRANT SELECT,INSERT ON audit_event TO gateway_runtime;
REVOKE UPDATE,DELETE,TRUNCATE ON audit_event FROM gateway_runtime;
