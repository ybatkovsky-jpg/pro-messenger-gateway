CREATE TABLE ai_conversation_control (
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 conversation_id uuid NOT NULL,
 opted_out boolean NOT NULL DEFAULT false,
 handed_off boolean NOT NULL DEFAULT false,
 PRIMARY KEY(tenant_id,account_id,conversation_id),
 FOREIGN KEY(tenant_id,account_id,conversation_id) REFERENCES conversation(tenant_id,account_id,id)
);
CREATE TABLE ai_review (
 tenant_id uuid NOT NULL,
 draft_id uuid NOT NULL,
 actor_id uuid NOT NULL,
 request_key uuid NOT NULL,
 decision text NOT NULL CHECK(decision IN ('approved','rejected')),
 body_hash text NOT NULL CHECK(length(body_hash)=64),
 message_id uuid,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant_id,draft_id),
 UNIQUE(tenant_id,request_key),
 FOREIGN KEY(tenant_id,draft_id) REFERENCES ai_draft(tenant_id,id),
 FOREIGN KEY(tenant_id,actor_id) REFERENCES membership(tenant_id,user_id),
 FOREIGN KEY(tenant_id,message_id) REFERENCES message(tenant_id,id),
 CHECK((decision='approved')=(message_id IS NOT NULL))
);
DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['ai_conversation_control','ai_review'] LOOP
 EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
 EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
 EXECUTE format('CREATE POLICY tenant_scope ON %I TO gateway_runtime USING (tenant_id=NULLIF(current_setting(''gateway.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting(''gateway.tenant_id'',true),'''')::uuid)',t);
 END LOOP;
END $$;
GRANT SELECT,INSERT,UPDATE ON ai_conversation_control TO gateway_runtime;
GRANT SELECT,INSERT ON ai_review TO gateway_runtime;
REVOKE UPDATE,DELETE,TRUNCATE ON ai_review FROM gateway_runtime;
