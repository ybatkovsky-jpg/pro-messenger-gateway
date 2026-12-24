CREATE TABLE bitrix_installation (
 tenant_id uuid NOT NULL REFERENCES tenant(id),
 id uuid NOT NULL,
 domain text NOT NULL UNIQUE,
 member_id text NOT NULL UNIQUE,
 status text NOT NULL CHECK (status IN ('active','reauthorize')),
 client_id text NOT NULL,
 refresh_reservation uuid,
 CHECK (refresh_reservation IS NULL OR status='active'),
 expires_at timestamptz NOT NULL,
 key_version integer NOT NULL CHECK (key_version>0),
 nonce bytea NOT NULL CHECK (octet_length(nonce)=12),
 ciphertext bytea NOT NULL CHECK (octet_length(ciphertext)>=16),
 PRIMARY KEY (tenant_id,id)
);
ALTER TABLE bitrix_installation ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_installation FORCE ROW LEVEL SECURITY;
CREATE POLICY bitrix_tenant ON bitrix_installation TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON bitrix_installation TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON bitrix_installation FROM gateway_runtime;
