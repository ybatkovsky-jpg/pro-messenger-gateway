ALTER TABLE crm_operation ADD COLUMN attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5);
ALTER TABLE crm_operation ADD COLUMN next_attempt_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE crm_operation ADD COLUMN contact_fields jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(contact_fields)='object');
ALTER TABLE crm_operation ADD COLUMN entity_fields jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(entity_fields)='object');
ALTER TABLE crm_identity ADD COLUMN create_intent boolean NOT NULL DEFAULT false;
ALTER TABLE crm_binding ADD COLUMN create_intent boolean NOT NULL DEFAULT false;
CREATE INDEX crm_operation_due ON crm_operation(tenant_id,status,next_attempt_at);
ALTER TABLE audit_event DROP CONSTRAINT audit_event_action_check;
ALTER TABLE audit_event ADD CHECK(action IN ('credential.store','credential.rotate','credential.read','queue.receive','queue.process','message.send','account.manage','consent.grant','consent.revoke','crm.request','crm.sync'));
