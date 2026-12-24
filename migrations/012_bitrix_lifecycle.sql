ALTER TABLE bitrix_installation DROP CONSTRAINT bitrix_installation_status_check;
ALTER TABLE bitrix_installation ADD CONSTRAINT bitrix_installation_status_check CHECK (status IN ('active','reauthorize','uninstalled'));
ALTER TABLE bitrix_installation ADD COLUMN uninstalled_at timestamptz;
ALTER TABLE bitrix_installation ADD CHECK ((status='uninstalled')=(uninstalled_at IS NOT NULL));
CREATE FUNCTION bitrix_terminal_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.status='uninstalled' AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'installation is terminal';
 END IF;
 RETURN NEW;
END;
$$;
CREATE TRIGGER bitrix_terminal_guard BEFORE UPDATE ON bitrix_installation FOR EACH ROW EXECUTE FUNCTION bitrix_terminal_guard();
CREATE TABLE bitrix_cleanup (
 tenant_id uuid NOT NULL,
 installation_id uuid NOT NULL,
 id uuid NOT NULL,
 kind text NOT NULL CHECK (kind IN ('unbind','deactivate','unregister')),
 target text NOT NULL,
 line_id bigint NOT NULL DEFAULT 0,
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','accepted','failed','uncertain','unavailable')),
 PRIMARY KEY (tenant_id,id),
 UNIQUE (tenant_id,installation_id,kind,target,line_id),
 FOREIGN KEY (tenant_id,installation_id) REFERENCES bitrix_installation(tenant_id,id)
);
ALTER TABLE bitrix_cleanup ENABLE ROW LEVEL SECURITY;
ALTER TABLE bitrix_cleanup FORCE ROW LEVEL SECURITY;
CREATE POLICY cleanup_tenant ON bitrix_cleanup TO gateway_runtime USING (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid);
GRANT SELECT,INSERT,UPDATE ON bitrix_cleanup TO gateway_runtime;
REVOKE DELETE,TRUNCATE ON bitrix_cleanup FROM gateway_runtime;
