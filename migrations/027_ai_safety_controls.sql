CREATE TABLE ai_global_control (singleton boolean PRIMARY KEY CHECK(singleton), enabled boolean NOT NULL);
INSERT INTO ai_global_control VALUES(true,true);
CREATE TABLE ai_account_control (
 tenant_id uuid NOT NULL, account_id uuid NOT NULL, enabled boolean NOT NULL,
 PRIMARY KEY(tenant_id,account_id),
 FOREIGN KEY(tenant_id,account_id) REFERENCES channel_account(tenant_id,id)
);
ALTER TABLE ai_account_control ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_account_control FORCE ROW LEVEL SECURITY;
CREATE FUNCTION lock_ai_controls(p_account uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE g boolean; a boolean;
BEGIN
 SELECT enabled INTO g FROM public.ai_global_control WHERE singleton FOR SHARE;
 IF NOT COALESCE(g,false) THEN RETURN false; END IF;
 SELECT enabled INTO a FROM public.ai_account_control
 WHERE tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid AND account_id=p_account FOR SHARE;
 RETURN COALESCE(a,true);
END $$;
REVOKE ALL ON FUNCTION lock_ai_controls(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lock_ai_controls(uuid) TO gateway_runtime;
-- Account control changes must serialize with AI operations even when no row exists.
CREATE FUNCTION fence_ai_account_control() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
BEGIN
 IF TG_OP='DELETE' THEN
  PERFORM pg_advisory_xact_lock(718202611,hashtext(OLD.tenant_id::text));
  RETURN OLD;
 END IF;
 PERFORM pg_advisory_xact_lock(718202611,hashtext(NEW.tenant_id::text));
 RETURN NEW;
END $$;
CREATE TRIGGER ai_account_control_fence BEFORE INSERT OR UPDATE OR DELETE ON ai_account_control
FOR EACH ROW EXECUTE FUNCTION fence_ai_account_control();
ALTER TABLE audit_event DROP CONSTRAINT audit_event_action_check;
ALTER TABLE audit_event ADD CHECK(action IN ('credential.store','credential.rotate','credential.read','queue.receive','queue.process','message.send','account.manage','consent.grant','consent.revoke','crm.request','crm.sync','ai.start','ai.draft','ai.tool','ai.review','ai.edit','ai.control'));
