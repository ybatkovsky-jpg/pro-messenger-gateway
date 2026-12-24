CREATE FUNCTION cleanup_anonymous_sessions() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE removed integer;
BEGIN
 DELETE FROM public.browser_session WHERE verifier IN (
  SELECT verifier FROM public.browser_session
  WHERE user_id IS NULL AND (revoked_at IS NOT NULL OR created_at <= clock_timestamp()-interval '8 hours' OR last_seen_at <= clock_timestamp()-interval '30 minutes')
  ORDER BY created_at LIMIT 100 FOR UPDATE SKIP LOCKED
 );
 GET DIAGNOSTICS removed = ROW_COUNT;
 RETURN removed;
END;
$$;
REVOKE ALL ON FUNCTION cleanup_anonymous_sessions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cleanup_anonymous_sessions() TO gateway_browser_auth;
