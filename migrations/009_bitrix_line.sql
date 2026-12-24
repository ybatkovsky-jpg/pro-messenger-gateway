CREATE TABLE bitrix_line (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 installation_id uuid NOT NULL,
 line_id bigint NOT NULL CHECK (line_id>0),
 connector_id text NOT NULL CHECK (connector_id ~ '^[a-z0-9_]+$'),
 account_id uuid NOT NULL,
 provider text NOT NULL DEFAULT 'telegram' CHECK (provider='telegram'),
 active boolean NOT NULL DEFAULT false,
 enabled boolean NOT NULL DEFAULT true,
 provisioning_reservation uuid,
 CHECK (enabled OR (NOT active AND provisioning_reservation IS NULL)),
 CHECK (NOT active OR provisioning_reservation IS NULL),
 PRIMARY KEY (tenant_id,id),
 UNIQUE (tenant_id,installation_id,line_id,connector_id),
 UNIQUE (tenant_id,installation_id,account_id),
 FOREIGN KEY (tenant_id,installation_id) REFERENCES bitrix_installation(tenant_id,id),
 FOREIGN KEY (tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider)
);
ALTER TABLE bitrix_line ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_line FORCE ROW LEVEL SECURITY;
CREATE POLICY bitrix_line_tenant ON bitrix_line TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON bitrix_line TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON bitrix_line FROM gateway_runtime;
