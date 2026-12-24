ALTER TABLE bitrix_reply ADD COLUMN binding_id uuid, ADD COLUMN line_id bigint, ADD COLUMN connector_id text, ADD COLUMN external_chat_id text;
ALTER TABLE bitrix_reply ADD FOREIGN KEY (tenant_id,binding_id) REFERENCES bitrix_line(tenant_id,id);
ALTER TABLE outbox ADD COLUMN accepted_at timestamptz;
ALTER TABLE bitrix_cleanup ADD COLUMN lease_token uuid, ADD COLUMN lease_expires_at timestamptz;
ALTER TABLE bitrix_cleanup ADD CHECK ((status='processing')=(lease_token IS NOT NULL AND lease_expires_at IS NOT NULL));
CREATE TABLE bitrix_receipt (
 tenant_id uuid NOT NULL,
 message_id uuid NOT NULL,
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','accepted','failed','uncertain')),
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5),
 next_attempt_at timestamptz NOT NULL DEFAULT now(),
 lease_token uuid,
 lease_expires_at timestamptz,
 PRIMARY KEY(tenant_id,message_id),
 FOREIGN KEY(tenant_id,message_id) REFERENCES outbox(tenant_id,message_id),
 CHECK ((status='processing')=(lease_token IS NOT NULL AND lease_expires_at IS NOT NULL))
);
ALTER TABLE bitrix_receipt ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_receipt FORCE ROW LEVEL SECURITY;
CREATE POLICY receipt_tenant ON bitrix_receipt TO gateway_runtime USING(tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK(tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON bitrix_receipt TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON bitrix_receipt FROM gateway_runtime;

ALTER TABLE bitrix_subscription ADD COLUMN uninstall_handler_url text;
ALTER TABLE bitrix_subscription ADD COLUMN uninstall_active boolean NOT NULL DEFAULT false;
ALTER TABLE bitrix_subscription ADD COLUMN uninstall_reservation uuid;
ALTER TABLE bitrix_cleanup ADD COLUMN event_name text NOT NULL DEFAULT 'ONIMCONNECTORMESSAGEADD';
