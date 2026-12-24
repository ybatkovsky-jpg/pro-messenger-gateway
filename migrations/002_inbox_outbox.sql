ALTER TABLE channel_account ADD UNIQUE (tenant_id,id,provider);
CREATE TABLE inbox_event (
 tenant_id uuid NOT NULL REFERENCES tenant(id),
 id uuid NOT NULL,
 account_id uuid NOT NULL,
 provider text NOT NULL,
 event_key text NOT NULL,
 payload jsonb NOT NULL,
 payload_hash text NOT NULL CHECK (length(payload_hash)=64),
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','materialized','failed')),
 attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (tenant_id,id),
 FOREIGN KEY (tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider),
 UNIQUE (tenant_id,account_id,provider,event_key)
);
ALTER TABLE outbox RENAME COLUMN available_at TO next_attempt_at;
ALTER TABLE outbox ADD COLUMN lease_token uuid,
 ADD COLUMN lease_expires_at timestamptz,
 ADD COLUMN last_error text,
 ADD CONSTRAINT outbox_lease_pair CHECK ((lease_token IS NULL) = (lease_expires_at IS NULL)),
 ADD CONSTRAINT outbox_processing_lease CHECK ((status='processing') = (lease_token IS NOT NULL));
CREATE TABLE delivery_attempt (
 tenant_id uuid NOT NULL,
 message_id uuid NOT NULL,
 lease_token uuid NOT NULL,
 attempt integer NOT NULL CHECK (attempt > 0),
 status text NOT NULL CHECK (status IN ('processing','accepted','retry','failed','uncertain','expired')),
 started_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 PRIMARY KEY (tenant_id,message_id,lease_token),
 UNIQUE (tenant_id,message_id,attempt),
 FOREIGN KEY (tenant_id,message_id) REFERENCES outbox(tenant_id,message_id)
);
ALTER TABLE inbox_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE inbox_event FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON inbox_event TO gateway_runtime USING (tenant_id = NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON inbox_event TO gateway_runtime;
ALTER TABLE delivery_attempt ENABLE ROW LEVEL SECURITY;
ALTER TABLE delivery_attempt FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON delivery_attempt TO gateway_runtime USING (tenant_id = NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON delivery_attempt TO gateway_runtime;
CREATE INDEX outbox_expiry_idx ON outbox(tenant_id,lease_expires_at) WHERE status='processing';
