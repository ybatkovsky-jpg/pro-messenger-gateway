CREATE TABLE app_user (
 id uuid PRIMARY KEY,
 active boolean NOT NULL DEFAULT true
);
CREATE TABLE membership (
 tenant_id uuid NOT NULL REFERENCES tenant(id),
 user_id uuid NOT NULL REFERENCES app_user(id),
 role text NOT NULL CHECK (role IN ('owner','admin','operator','auditor','service')),
 active boolean NOT NULL DEFAULT true,
 PRIMARY KEY (tenant_id,user_id)
);
ALTER TABLE app_user ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_user FORCE ROW LEVEL SECURITY;
ALTER TABLE membership ENABLE ROW LEVEL SECURITY;
ALTER TABLE membership FORCE ROW LEVEL SECURITY;
CREATE POLICY self_identity ON app_user FOR SELECT TO gateway_runtime
 USING (id = NULLIF(current_setting('gateway.user_id',true),'')::uuid);
CREATE POLICY self_membership ON membership FOR SELECT TO gateway_runtime
 USING (user_id = NULLIF(current_setting('gateway.user_id',true),'')::uuid);
GRANT SELECT ON app_user,membership TO gateway_runtime;
REVOKE INSERT,UPDATE,DELETE,TRUNCATE ON app_user,membership FROM gateway_runtime;

CREATE TABLE membership_account (
 tenant_id uuid NOT NULL,
 user_id uuid NOT NULL,
 account_id uuid NOT NULL,
 PRIMARY KEY (tenant_id,user_id,account_id),
 FOREIGN KEY (tenant_id,user_id) REFERENCES membership(tenant_id,user_id),
 FOREIGN KEY (tenant_id,account_id) REFERENCES channel_account(tenant_id,id)
);
ALTER TABLE membership_account ENABLE ROW LEVEL SECURITY;
ALTER TABLE membership_account FORCE ROW LEVEL SECURITY;
CREATE POLICY self_assignment ON membership_account FOR SELECT TO gateway_runtime
 USING (user_id=NULLIF(current_setting('gateway.user_id',true),'')::uuid AND tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT ON membership_account TO gateway_runtime;
REVOKE INSERT,UPDATE,DELETE,TRUNCATE ON membership_account FROM gateway_runtime;
