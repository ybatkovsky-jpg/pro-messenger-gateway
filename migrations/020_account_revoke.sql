CREATE FUNCTION disable_telegram_installation(p_account uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
DECLARE t uuid:=NULLIF(current_setting('gateway.tenant_id',true),'')::uuid;
DECLARE u uuid:=NULLIF(current_setting('gateway.user_id',true),'')::uuid;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM public.membership m JOIN public.app_user a ON a.id=m.user_id WHERE m.tenant_id=t AND m.user_id=u AND m.active AND a.active AND m.role IN ('owner','admin'))
 OR NOT EXISTS(SELECT 1 FROM public.channel_account WHERE tenant_id=t AND id=p_account AND NOT active)
 THEN RAISE EXCEPTION 'installation disable denied'; END IF;
 UPDATE public.telegram_installation SET active=false WHERE tenant_id=t AND account_id=p_account;
END;
$$;
REVOKE ALL ON FUNCTION disable_telegram_installation(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION disable_telegram_installation(uuid) TO gateway_runtime;
CREATE FUNCTION account_terminal_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
BEGIN
 IF NOT OLD.active AND (NEW.active OR NEW.generation<>OLD.generation) THEN RAISE EXCEPTION 'account revoked'; END IF;
 IF OLD.active AND NOT NEW.active AND NEW.generation<>OLD.generation+1 THEN RAISE EXCEPTION 'generation mismatch'; END IF;
 IF OLD.active AND NEW.active AND NEW.generation<>OLD.generation THEN RAISE EXCEPTION 'generation mismatch'; END IF;
 RETURN NEW;
END;
$$;
CREATE TRIGGER account_terminal BEFORE UPDATE ON channel_account FOR EACH ROW EXECUTE FUNCTION account_terminal_guard();
