CREATE TABLE max_rate_reservation (
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 id uuid NOT NULL,
 chat_id text NOT NULL,
 reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant_id,account_id,id),
 FOREIGN KEY(tenant_id,account_id) REFERENCES channel_account(tenant_id,id)
);
CREATE INDEX max_rate_window ON max_rate_reservation(tenant_id,account_id,reserved_at);
ALTER TABLE max_rate_reservation ENABLE ROW LEVEL SECURITY;
ALTER TABLE max_rate_reservation FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON max_rate_reservation TO gateway_runtime
 USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid)
 WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,DELETE ON max_rate_reservation TO gateway_runtime;
