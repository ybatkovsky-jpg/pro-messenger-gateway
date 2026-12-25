-- Administrative control audit is independent of tenant-scoped audit_event.
CREATE TABLE ai_control_audit (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 db_login name NOT NULL,
 control_name text NOT NULL CHECK (control_name IN ('ai_policy','ai_account_control','ai_global_control')),
 tenant_id uuid,
 account_id uuid,
 old_enabled boolean,
 new_enabled boolean,
 operation text NOT NULL CHECK (operation IN ('INSERT','UPDATE','DELETE'))
);
REVOKE ALL ON ai_control_audit FROM PUBLIC, gateway_runtime;

CREATE FUNCTION append_ai_control_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE before_row jsonb; after_row jsonb; scope_row jsonb;
BEGIN
 IF TG_OP <> 'INSERT' THEN before_row := to_jsonb(OLD); END IF;
 IF TG_OP <> 'DELETE' THEN after_row := to_jsonb(NEW); END IF;
 IF TG_OP = 'UPDATE' AND before_row->'enabled' IS NOT DISTINCT FROM after_row->'enabled'
    AND before_row->'tenant_id' IS NOT DISTINCT FROM after_row->'tenant_id'
    AND before_row->'account_id' IS NOT DISTINCT FROM after_row->'account_id' THEN
  RETURN NULL;
 END IF;
 scope_row := COALESCE(after_row,before_row);
 INSERT INTO public.ai_control_audit
 (db_login,control_name,tenant_id,account_id,old_enabled,new_enabled,operation)
 VALUES (session_user,TG_TABLE_NAME,(scope_row->>'tenant_id')::uuid,
 (scope_row->>'account_id')::uuid,(before_row->>'enabled')::boolean,
 (after_row->>'enabled')::boolean,TG_OP);
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION append_ai_control_audit() FROM PUBLIC;

CREATE TRIGGER ai_policy_admin_audit AFTER INSERT OR UPDATE OR DELETE ON ai_policy
FOR EACH ROW EXECUTE FUNCTION append_ai_control_audit();
CREATE TRIGGER ai_account_admin_audit AFTER INSERT OR UPDATE OR DELETE ON ai_account_control
FOR EACH ROW EXECUTE FUNCTION append_ai_control_audit();
CREATE TRIGGER ai_global_admin_audit AFTER INSERT OR UPDATE OR DELETE ON ai_global_control
FOR EACH ROW EXECUTE FUNCTION append_ai_control_audit();

CREATE FUNCTION reject_ai_control_audit_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 RAISE EXCEPTION 'ai_control_audit is append-only' USING ERRCODE='42501';
END $$;
CREATE TRIGGER ai_control_audit_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON ai_control_audit
FOR EACH STATEMENT EXECUTE FUNCTION reject_ai_control_audit_mutation();
