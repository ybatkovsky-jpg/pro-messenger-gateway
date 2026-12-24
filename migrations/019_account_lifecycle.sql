ALTER TABLE channel_account ADD COLUMN active boolean NOT NULL DEFAULT true;
ALTER TABLE channel_account ADD COLUMN generation bigint NOT NULL DEFAULT 1 CHECK(generation>0);
CREATE TABLE telegram_setup_request (
 tenant_id uuid NOT NULL,
 request_key uuid NOT NULL,
 account_id uuid NOT NULL,
 fingerprint bytea NOT NULL CHECK(octet_length(fingerprint)=32),
 PRIMARY KEY(tenant_id,request_key),
 FOREIGN KEY(tenant_id,account_id) REFERENCES channel_account(tenant_id,id)
);
ALTER TABLE telegram_setup_request ENABLE ROW LEVEL SECURITY;
ALTER TABLE telegram_setup_request FORCE ROW LEVEL SECURITY;
CREATE POLICY setup_tenant ON telegram_setup_request TO gateway_runtime USING(tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK(tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT ON telegram_setup_request TO gateway_runtime;
CREATE FUNCTION register_telegram_installation(p_id uuid,p_account uuid,p_service uuid,p_hash bytea,p_bot bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE t uuid:=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid;
DECLARE u uuid:=NULLIF(current_setting('gateway.user_id',true),'')::uuid;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM public.membership m JOIN public.app_user a ON a.id=m.user_id WHERE m.tenant_id=t AND m.user_id=u AND m.active AND a.active AND m.role IN ('owner','admin'))
 OR NOT EXISTS(SELECT 1 FROM public.membership m JOIN public.app_user a ON a.id=m.user_id WHERE m.tenant_id=t AND m.user_id=p_service AND m.active AND a.active AND m.role='service')
 THEN RAISE EXCEPTION 'installation denied'; END IF;
 INSERT INTO public.telegram_installation(opaque_id,tenant_id,account_id,service_user_id,secret_hash,bot_id) VALUES(p_id,t,p_account,p_service,p_hash,p_bot);
END;
$$;
REVOKE ALL ON FUNCTION register_telegram_installation(uuid,uuid,uuid,bytea,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION register_telegram_installation(uuid,uuid,uuid,bytea,bigint) TO gateway_runtime;
