CREATE TABLE max_installation (
 opaque_id uuid PRIMARY KEY,
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 provider text NOT NULL DEFAULT 'max' CHECK(provider='max'),
 service_user_id uuid NOT NULL,
 secret_hash bytea NOT NULL CHECK(octet_length(secret_hash)=32),
 bot_id bigint NOT NULL CHECK(bot_id>0),
 UNIQUE(tenant_id,account_id),
 FOREIGN KEY(tenant_id,account_id,provider) REFERENCES channel_account(tenant_id,id,provider),
 FOREIGN KEY(tenant_id,service_user_id) REFERENCES membership(tenant_id,user_id)
);
ALTER TABLE max_installation ENABLE ROW LEVEL SECURITY;
ALTER TABLE max_installation FORCE ROW LEVEL SECURITY;
REVOKE ALL ON max_installation FROM PUBLIC,gateway_runtime;
CREATE FUNCTION resolve_max_installation(p_id uuid)
RETURNS TABLE(tenant_id uuid,account_id uuid,user_id uuid,secret_hash bytea,bot_id bigint)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT x.tenant_id,x.account_id,x.service_user_id,x.secret_hash,x.bot_id
 FROM max_installation x
 JOIN channel_account a ON a.tenant_id=x.tenant_id AND a.id=x.account_id AND a.active
 JOIN membership m ON m.tenant_id=x.tenant_id AND m.user_id=x.service_user_id AND m.active AND m.role='service'
 JOIN app_user u ON u.id=m.user_id AND u.active
 WHERE x.opaque_id=p_id
$$;
REVOKE ALL ON FUNCTION resolve_max_installation(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_max_installation(uuid) TO gateway_runtime;
CREATE TABLE max_conflict (
 tenant_id uuid NOT NULL,
 account_id uuid NOT NULL,
 event_key text NOT NULL,
 payload_hash text NOT NULL CHECK(length(payload_hash)=64),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,account_id,event_key,payload_hash),
 FOREIGN KEY(tenant_id,account_id) REFERENCES channel_account(tenant_id,id)
);
ALTER TABLE max_conflict ENABLE ROW LEVEL SECURITY;
ALTER TABLE max_conflict FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON max_conflict TO gateway_runtime USING(tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK(tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT ON max_conflict TO gateway_runtime;
ALTER TABLE inbox_event ADD COLUMN max_webhook boolean NOT NULL DEFAULT false CHECK(NOT max_webhook OR provider='max');
