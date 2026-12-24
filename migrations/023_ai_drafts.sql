CREATE TABLE ai_policy (
 tenant_id uuid PRIMARY KEY REFERENCES tenant(id),
 enabled boolean NOT NULL DEFAULT false
);
CREATE TABLE ai_daily_budget (
 tenant_id uuid NOT NULL REFERENCES tenant(id),
 day date NOT NULL,
 reserved_tokens integer NOT NULL CHECK(reserved_tokens BETWEEN 0 AND 100000),
 PRIMARY KEY(tenant_id,day)
);
CREATE TABLE ai_run (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 account_id uuid NOT NULL,
 conversation_id uuid NOT NULL,
 actor_id uuid NOT NULL,
 generation bigint NOT NULL CHECK(generation>0),
 request_key uuid NOT NULL,
 status text NOT NULL CHECK(status IN ('running','drafted','failed','handed_off','expired')),
 model_calls integer NOT NULL DEFAULT 0 CHECK(model_calls BETWEEN 0 AND 4),
 tool_calls integer NOT NULL DEFAULT 0 CHECK(tool_calls BETWEEN 0 AND 6),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 deadline timestamptz NOT NULL,
 PRIMARY KEY(tenant_id,id),
 UNIQUE(tenant_id,request_key),
 FOREIGN KEY(tenant_id,account_id,conversation_id) REFERENCES conversation(tenant_id,account_id,id),
 FOREIGN KEY(tenant_id,actor_id) REFERENCES membership(tenant_id,user_id)
);
CREATE UNIQUE INDEX ai_one_running ON ai_run(tenant_id,account_id,conversation_id) WHERE status='running';
CREATE TABLE ai_draft (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 run_id uuid NOT NULL,
 version integer NOT NULL CHECK(version>0),
 body text NOT NULL CHECK(length(body) BETWEEN 1 AND 4096),
 body_hash text NOT NULL CHECK(length(body_hash)=64),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant_id,id),
 UNIQUE(tenant_id,run_id,version),
 FOREIGN KEY(tenant_id,run_id) REFERENCES ai_run(tenant_id,id)
);
DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['ai_policy','ai_daily_budget','ai_run','ai_draft'] LOOP
  EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY tenant_scope ON %I TO gateway_runtime USING (tenant_id=NULLIF(current_setting(''gateway.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting(''gateway.tenant_id'',true),'''')::uuid)',t);
 END LOOP;
END $$;
GRANT SELECT,UPDATE ON ai_policy TO gateway_runtime;
GRANT SELECT,INSERT,UPDATE ON ai_daily_budget,ai_run TO gateway_runtime;
GRANT SELECT,INSERT ON ai_draft TO gateway_runtime;
REVOKE UPDATE,DELETE,TRUNCATE ON ai_draft FROM gateway_runtime;
