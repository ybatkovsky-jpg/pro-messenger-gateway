CREATE FUNCTION lock_ai_policy() RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public
AS $$
 SELECT COALESCE((SELECT enabled FROM public.ai_policy
 WHERE tenant_id=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid
 FOR SHARE),false)
$$;
REVOKE ALL ON FUNCTION lock_ai_policy() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lock_ai_policy() TO gateway_runtime;
REVOKE UPDATE ON ai_policy FROM gateway_runtime;
