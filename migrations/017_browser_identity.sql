CREATE FUNCTION browser_memberships(p_user uuid)
RETURNS TABLE(tenant_id uuid, role text)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public
AS $$ SELECT m.tenant_id,m.role FROM public.membership m JOIN public.app_user u ON u.id=m.user_id
WHERE m.user_id=p_user AND m.active AND u.active AND m.role IN ('owner','admin','operator','auditor') $$;
REVOKE ALL ON FUNCTION browser_memberships(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION browser_memberships(uuid) TO gateway_browser_auth;
