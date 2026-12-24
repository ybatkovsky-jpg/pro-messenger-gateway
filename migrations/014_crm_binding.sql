-- Historical conversations are not assumed to be private.
ALTER TABLE conversation ADD COLUMN telegram_chat_type text CHECK (telegram_chat_type IN ('private','group','supergroup','channel'));
CREATE TABLE crm_identity (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 installation_id uuid NOT NULL,
 account_id uuid NOT NULL,
 provider text NOT NULL DEFAULT 'telegram' CHECK(provider='telegram'),
 external_subject_id text NOT NULL CHECK(external_subject_id ~ '^[1-9][0-9]{0,18}$'),
 origin_key uuid NOT NULL,
 crm_contact_id bigint CHECK(crm_contact_id>0),
 PRIMARY KEY(tenant_id,id),
 UNIQUE(tenant_id,installation_id,account_id,external_subject_id),
 UNIQUE(tenant_id,installation_id,account_id,id),
 UNIQUE(tenant_id,installation_id,origin_key),
 FOREIGN KEY(tenant_id,installation_id) REFERENCES bitrix_installation(tenant_id,id),
 FOREIGN KEY(tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider)
);
CREATE TABLE crm_binding (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 installation_id uuid NOT NULL,
 account_id uuid NOT NULL,
 conversation_id uuid NOT NULL,
 identity_id uuid NOT NULL,
 entity_type text NOT NULL DEFAULT 'deal' CHECK(entity_type IN ('deal','lead')),
 crm_entity_id bigint CHECK(crm_entity_id>0),
 origin_key uuid NOT NULL,
 PRIMARY KEY(tenant_id,id),
 UNIQUE(tenant_id,installation_id,account_id,conversation_id),
 UNIQUE(tenant_id,installation_id,origin_key),
 FOREIGN KEY(tenant_id,installation_id,account_id,identity_id) REFERENCES crm_identity(tenant_id,installation_id,account_id,id),
 FOREIGN KEY(tenant_id,account_id,conversation_id) REFERENCES conversation(tenant_id,account_id,id)
);
CREATE TABLE crm_operation (
 tenant_id uuid NOT NULL,
 id uuid NOT NULL,
 binding_id uuid NOT NULL,
 request_key uuid NOT NULL,
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','accepted','failed','uncertain','conflict')),
 lease_token uuid,
 lease_expires_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,id),
 UNIQUE(tenant_id,request_key),
 FOREIGN KEY(tenant_id,binding_id) REFERENCES crm_binding(tenant_id,id),
 CHECK ((lease_token IS NULL)=(lease_expires_at IS NULL)),
 CHECK ((status='processing')=(lease_token IS NOT NULL))
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['crm_identity','crm_binding','crm_operation'] LOOP
 EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
 EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
 EXECUTE format('CREATE POLICY tenant_scope ON %I TO gateway_runtime USING (tenant_id=NULLIF(current_setting(''gateway.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting(''gateway.tenant_id'',true),'''')::uuid)',t);
 EXECUTE format('GRANT SELECT,INSERT,UPDATE ON %I TO gateway_runtime',t);
 EXECUTE format('REVOKE DELETE,TRUNCATE ON %I FROM gateway_runtime',t);
 END LOOP;
END $$;
ALTER TABLE audit_event DROP CONSTRAINT audit_event_action_check;
ALTER TABLE audit_event ADD CHECK(action IN ('credential.store','credential.rotate','credential.read','queue.receive','queue.process','message.send','account.manage','consent.grant','consent.revoke','crm.request'));
