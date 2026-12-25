ALTER TABLE conversation ADD COLUMN inbound_revision bigint NOT NULL DEFAULT 0 CHECK (inbound_revision>=0);
ALTER TABLE ai_run ADD COLUMN inbound_revision bigint CHECK (inbound_revision>=0);
CREATE FUNCTION bump_inbound_revision() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
BEGIN
 IF TG_OP='DELETE' THEN
  IF OLD.direction='inbound' THEN UPDATE public.conversation SET inbound_revision=inbound_revision+1 WHERE tenant_id=OLD.tenant_id AND account_id=OLD.account_id AND id=OLD.conversation_id; END IF;
  RETURN OLD;
 END IF;
 IF TG_OP='UPDATE' THEN
  IF OLD.direction='inbound' THEN UPDATE public.conversation SET inbound_revision=inbound_revision+1 WHERE tenant_id=OLD.tenant_id AND account_id=OLD.account_id AND id=OLD.conversation_id; END IF;
 END IF;
 IF NEW.direction='inbound' THEN UPDATE public.conversation SET inbound_revision=inbound_revision+1 WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=NEW.conversation_id; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER message_inbound_revision AFTER INSERT OR UPDATE OR DELETE ON message FOR EACH ROW EXECUTE FUNCTION bump_inbound_revision();
