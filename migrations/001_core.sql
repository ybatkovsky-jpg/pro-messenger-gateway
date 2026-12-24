CREATE TABLE tenant (
 id uuid PRIMARY KEY,
 name text NOT NULL CHECK (length(trim(name)) > 0)
);
CREATE TABLE channel_account (
 tenant_id uuid NOT NULL REFERENCES tenant(id),
 id uuid NOT NULL,
 provider text NOT NULL CHECK (provider IN ('telegram','max','whatsapp')),
 external_id text NOT NULL,
 PRIMARY KEY (tenant_id,id),
 UNIQUE (tenant_id,provider,external_id)
);
CREATE TABLE conversation (
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 id uuid NOT NULL,
 external_chat_id text NOT NULL,
 PRIMARY KEY (tenant_id,account_id,id),
 FOREIGN KEY (tenant_id,account_id) REFERENCES channel_account(tenant_id,id),
 UNIQUE (tenant_id,account_id,external_chat_id)
);
CREATE TABLE message (
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 conversation_id uuid NOT NULL,
 id uuid NOT NULL,
 direction text NOT NULL CHECK (direction IN ('inbound','outbound')),
 idempotency_key text NOT NULL,
 body text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (tenant_id,id),
 FOREIGN KEY (tenant_id,account_id,conversation_id) REFERENCES conversation(tenant_id,account_id,id),
 UNIQUE (tenant_id,account_id,direction,idempotency_key)
);
CREATE TABLE outbox (
 tenant_id uuid NOT NULL,
 message_id uuid NOT NULL,
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','accepted','failed','uncertain')),
 attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
 available_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (tenant_id,message_id),
 FOREIGN KEY (tenant_id,message_id) REFERENCES message(tenant_id,id)
);
CREATE INDEX outbox_pending_idx ON outbox(available_at) WHERE status='pending';
DO $$
BEGIN
 PERFORM pg_advisory_xact_lock(718202602);
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gateway_runtime') THEN
  CREATE ROLE gateway_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB;
 END IF;
 IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='gateway_runtime' AND
  (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)) THEN
  RAISE EXCEPTION 'Unsafe gateway_runtime role';
 END IF;
END $$;
GRANT USAGE ON SCHEMA public TO gateway_runtime;
ALTER TABLE tenant ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON tenant TO gateway_runtime USING (id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid) WITH CHECK (id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON tenant TO gateway_runtime;
ALTER TABLE channel_account ENABLE ROW LEVEL SECURITY;
ALTER TABLE channel_account FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON channel_account TO gateway_runtime USING (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON channel_account TO gateway_runtime;
ALTER TABLE conversation ENABLE ROW LEVEL SECURITY;
ALTER TABLE conversation FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON conversation TO gateway_runtime USING (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON conversation TO gateway_runtime;
ALTER TABLE message ENABLE ROW LEVEL SECURITY;
ALTER TABLE message FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON message TO gateway_runtime USING (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON message TO gateway_runtime;
ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE outbox FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON outbox TO gateway_runtime USING (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('gateway.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON outbox TO gateway_runtime;
