ALTER TABLE outbox ADD COLUMN provider_message_id text;
ALTER TABLE outbox ADD CONSTRAINT provider_acceptance CHECK (provider_message_id IS NULL OR status='accepted');
ALTER TABLE message ADD COLUMN proactive_scope text CHECK (proactive_scope IN ('marketing','service_updates'));
