from uuid import UUID,uuid4
from psycopg.types.json import Jsonb

def _trusted_fields(fields,allowed):
    if fields is None:return {}
    if not isinstance(fields,dict) or set(fields)-allowed or any(not isinstance(v,str) or not v.strip() or len(v)>255 or "\x00" in v for v in fields.values()):
        raise ValueError("invalid trusted fields")
    return dict(fields)

from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append

class BindingConflict(ValueError):
    pass

def request_binding(pool,user,tenant,installation,account,conversation,request_key,*,entity_type="deal",contact_fields=None,entity_fields=None):
    contact_fields=_trusted_fields(contact_fields,{"name","lastName"})
    entity_fields=_trusted_fields(entity_fields,{"title"})
    if entity_type not in ("deal","lead"):
        raise ValueError("invalid entity type")
    installation,account,conversation,request_key=map(lambda x:UUID(str(x)),(installation,account,conversation,request_key))
    with _authorized_transaction(pool,user,tenant,"crm.request",account) as conn:
        if not conn.execute("SELECT 1 FROM bitrix_installation WHERE tenant_id=%s AND id=%s AND status='active' FOR SHARE",(tenant,installation)).fetchone():
            raise AccessDenied("installation unavailable")
        row=conn.execute("""SELECT c.external_chat_id FROM conversation c JOIN channel_account a ON a.tenant_id=c.tenant_id AND a.id=c.account_id
            WHERE c.tenant_id=%s AND c.account_id=%s AND c.id=%s AND c.telegram_chat_type='private' AND a.provider='telegram' AND a.active FOR SHARE OF a FOR UPDATE OF c""",(tenant,account,conversation)).fetchone()
        if not row:
            raise AccessDenied("private conversation required")
        subject=row[0]
        if not conn.execute("""SELECT 1 FROM message WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s AND direction='inbound' AND inbound_sender_id=%s AND inbound_provider_message_id IS NOT NULL""",(tenant,account,conversation,subject)).fetchone():
            raise AccessDenied("verified sender required")
        if conn.execute("""SELECT 1 FROM message WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s AND direction='inbound' AND inbound_sender_id IS NOT NULL AND inbound_sender_id<>%s""",(tenant,account,conversation,subject)).fetchone():
            raise BindingConflict("sender conflict")
        identity=conn.execute("""INSERT INTO crm_identity(tenant_id,id,installation_id,account_id,external_subject_id,origin_key)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (tenant_id,installation_id,account_id,external_subject_id) DO NOTHING RETURNING id""",(tenant,uuid4(),installation,account,subject,uuid4())).fetchone()
        if not identity:
            identity=conn.execute("SELECT id FROM crm_identity WHERE tenant_id=%s AND installation_id=%s AND account_id=%s AND external_subject_id=%s",(tenant,installation,account,subject)).fetchone()
        binding=conn.execute("""INSERT INTO crm_binding(tenant_id,id,installation_id,account_id,conversation_id,identity_id,entity_type,origin_key)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (tenant_id,installation_id,account_id,conversation_id) DO NOTHING RETURNING id,identity_id,entity_type""",(tenant,uuid4(),installation,account,conversation,identity[0],entity_type,uuid4())).fetchone()
        if not binding:
            binding=conn.execute("SELECT id,identity_id,entity_type FROM crm_binding WHERE tenant_id=%s AND installation_id=%s AND account_id=%s AND conversation_id=%s",(tenant,installation,account,conversation)).fetchone()
        if binding[1:]!=(identity[0],entity_type):
            raise BindingConflict("binding conflict")
        op=conn.execute("""INSERT INTO crm_operation(tenant_id,id,binding_id,request_key,contact_fields,entity_fields) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (tenant_id,request_key) DO NOTHING RETURNING id""",(tenant,uuid4(),binding[0],request_key,Jsonb(contact_fields),Jsonb(entity_fields))).fetchone()
        if not op:
            old=conn.execute("SELECT id,binding_id,contact_fields,entity_fields FROM crm_operation WHERE tenant_id=%s AND request_key=%s",(tenant,request_key)).fetchone()
            if old[1:]!=(binding[0],contact_fields,entity_fields):
                raise BindingConflict("request conflict")
            return old[0],binding[0]
        _append(conn,user,tenant,"crm.request",binding[0],request_id=request_key)
        return op[0],binding[0]

def read_bindings(pool,user,tenant,account):
    with _authorized_transaction(pool,user,tenant,"crm.read",account) as conn:
        return conn.execute("SELECT id,conversation_id,identity_id,entity_type,crm_entity_id FROM crm_binding WHERE tenant_id=%s AND account_id=%s",(tenant,account)).fetchall()
