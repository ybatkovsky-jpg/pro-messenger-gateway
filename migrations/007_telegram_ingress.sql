CREATE TABLE telegram_installation (
 opaque_id uuid PRIMARY KEY,
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 provider text NOT NULL DEFAULT 'telegram' CHECK (provider='telegram'),
 service_user_id uuid NOT NULL,
 secret_hash bytea NOT NULL CHECK (octet_length(secret_hash)=32),
 bot_id bigint NOT NULL CHECK (bot_id>0),
 active boolean NOT NULL DEFAULT true,
 UNIQUE (tenant_id,account_id),
 FOREIGN KEY (tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider),
 FOREIGN KEY (tenant_id,service_user_id) REFERENCES membership(tenant_id,user_id)
);
ALTER TABLE telegram_installation ENABLE ROW LEVEL SECURITY;
ALTER TABLE telegram_installation FORCE ROW LEVEL SECURITY;
REVOKE ALL ON telegram_installation FROM PUBLIC,gateway_runtime;
CREATE FUNCTION resolve_telegram_installation(p_id uuid)
RETURNS TABLE(tenant_id uuid,account_id uuid,service_user_id uuid,secret_hash bytea,bot_id bigint)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT i.tenant_id,i.account_id,i.service_user_id,i.secret_hash,i.bot_id
 FROM public.telegram_installation i
 JOIN public.membership m ON m.tenant_id=i.tenant_id AND m.user_id=i.service_user_id
 JOIN public.app_user u ON u.id=m.user_id
 WHERE i.opaque_id=p_id AND i.active AND m.active AND m.role='service' AND u.active
$$;
REVOKE ALL ON FUNCTION resolve_telegram_installation(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_telegram_installation(uuid) TO gateway_runtime;
ALTER TABLE message ADD COLUMN inbound_provider_message_id text;
ALTER TABLE message ADD COLUMN inbound_sender_id text;
ALTER TABLE message ADD COLUMN inbound_sent_at timestamptz;
ALTER TABLE inbox_event ADD COLUMN telegram_webhook boolean NOT NULL DEFAULT false;
