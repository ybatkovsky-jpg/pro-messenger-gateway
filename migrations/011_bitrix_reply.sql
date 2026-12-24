CREATE TABLE bitrix_subscription (
 tenant_id uuid NOT NULL,
 installation_id uuid NOT NULL,
 handler_url text NOT NULL,
 active boolean NOT NULL DEFAULT false,
 reservation uuid,
 PRIMARY KEY (tenant_id,installation_id),
 FOREIGN KEY (tenant_id,installation_id) REFERENCES bitrix_installation(tenant_id,id),
 CHECK (NOT active OR reservation IS NULL)
);
CREATE TABLE bitrix_reply (
 tenant_id uuid NOT NULL,
 installation_id uuid NOT NULL,
 im_chat_id bigint NOT NULL CHECK (im_chat_id>0),
 im_message_id bigint NOT NULL CHECK (im_message_id>0),
 payload_hash text NOT NULL CHECK (length(payload_hash)=64),
 message_id uuid NOT NULL,
 PRIMARY KEY (tenant_id,installation_id,im_chat_id,im_message_id),
 FOREIGN KEY (tenant_id,installation_id) REFERENCES bitrix_installation(tenant_id,id),
 FOREIGN KEY (tenant_id,message_id) REFERENCES message(tenant_id,id) DEFERRABLE INITIALLY DEFERRED
);
ALTER TABLE bitrix_subscription ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_subscription FORCE ROW LEVEL SECURITY;
ALTER TABLE bitrix_reply ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_reply FORCE ROW LEVEL SECURITY;
CREATE POLICY subscription_tenant ON bitrix_subscription TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
CREATE POLICY reply_tenant ON bitrix_reply TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON bitrix_subscription TO gateway_runtime;
GRANT SELECT,INSERT ON bitrix_reply TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON bitrix_subscription FROM gateway_runtime;
REVOKE UPDATE,DELETE,TRUNCATE ON bitrix_reply FROM gateway_runtime;
