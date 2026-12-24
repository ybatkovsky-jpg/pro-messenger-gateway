CREATE TABLE bitrix_delivery (
 tenant_id uuid NOT NULL,
 message_id uuid NOT NULL,
 status text NOT NULL DEFAULT 'blocked' CHECK (status IN ('blocked','pending','processing','accepted','failed','uncertain')),
 attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
 next_attempt_at timestamptz NOT NULL DEFAULT now(),
 lease_token uuid,
 lease_expires_at timestamptz,
 binding_id uuid,
 CHECK ((lease_token IS NULL)=(lease_expires_at IS NULL)),
 CHECK ((status='processing')=(lease_token IS NOT NULL)),
 PRIMARY KEY (tenant_id,message_id),
 FOREIGN KEY (tenant_id,message_id) REFERENCES message(tenant_id,id),
 FOREIGN KEY (tenant_id,binding_id) REFERENCES bitrix_line(tenant_id,id)
);
CREATE INDEX bitrix_delivery_due ON bitrix_delivery(tenant_id,status,next_attempt_at);
ALTER TABLE bitrix_delivery ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_delivery FORCE ROW LEVEL SECURITY;
CREATE POLICY bitrix_delivery_tenant ON bitrix_delivery TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON bitrix_delivery TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON bitrix_delivery FROM gateway_runtime;
INSERT INTO bitrix_delivery(tenant_id,message_id)
SELECT m.tenant_id,m.id FROM message m JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id
WHERE a.provider='telegram' AND m.direction='inbound' AND m.inbound_provider_message_id IS NOT NULL AND m.inbound_sender_id IS NOT NULL AND m.inbound_sent_at IS NOT NULL ON CONFLICT (tenant_id,message_id) DO NOTHING;
