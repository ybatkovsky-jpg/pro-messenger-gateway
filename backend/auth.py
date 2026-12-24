"""Application boundary. Identity must come from a verified server-side principal."""
from contextlib import contextmanager
from uuid import UUID

PERMISSIONS = {
    "owner": frozenset({"tenant.read","conversation.read","message.read","message.send","account.manage","membership.manage","credential.manage","audit.read","audit.write","consent.manage","consent.read","crm.request","crm.read"}),
    "admin": frozenset({"tenant.read","conversation.read","message.read","message.send","account.manage","credential.manage","audit.read","audit.write","consent.manage","consent.read","crm.request","crm.read"}),
    "operator": frozenset({"conversation.read","message.read","message.send","consent.read","crm.request","crm.read"}),
    "auditor": frozenset({"tenant.read","conversation.read","message.read","audit.read","consent.read","crm.read"}),
    "service": frozenset({"queue.receive","queue.process","credential.read","audit.write","crm.read","crm.sync"}),
}

class AccessDenied(PermissionError):
    pass

@contextmanager
def _authorized_transaction(pool, verified_user_id, requested_tenant_id, action, account=None):
    """Only trusted authentication middleware may supply verified_user_id.
    Requested tenant is a selector, never proof of membership.
    Raw connection is for trusted repository code, not arbitrary client SQL.
    """
    user = UUID(str(verified_user_id))
    tenant = UUID(str(requested_tenant_id))
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('gateway.tenant_id','',true)")
            conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(user),))
            row = conn.execute("""SELECT m.role FROM membership m JOIN app_user u ON u.id=m.user_id
                WHERE m.user_id=%s AND m.tenant_id=%s AND m.active AND u.active""",(user,tenant)).fetchone()
            if not row or action not in PERMISSIONS.get(row[0],frozenset()):
                raise AccessDenied("access denied")
            conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
            if row[0]=="operator":
                if account is None or not conn.execute("SELECT 1 FROM membership_account WHERE tenant_id=%s AND user_id=%s AND account_id=%s",(tenant,user,account)).fetchone():
                    raise AccessDenied("account denied")
            yield conn


def read_messages(pool,user,tenant,account):
    with _authorized_transaction(pool,user,tenant,"message.read",account) as conn:
        return conn.execute("SELECT id,body FROM message WHERE tenant_id=%s AND account_id=%s",(tenant,account)).fetchall()

def create_account(pool,user,tenant,account,provider,external_id):
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,%s,%s)",(tenant,account,provider,external_id))
        from backend.audit import _append
        _append(conn,user,tenant,"account.manage",account)

def send_message(pool,user,tenant,account,conversation,body,key,*,proactive=False,scope=None):
    from uuid import uuid4
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active FOR SHARE",(tenant,account)).fetchone():
            raise AccessDenied("account inactive")
        if proactive:
            from backend.consent import _require_for_conversation
            _require_for_conversation(conn,tenant,account,conversation,scope)
        mid=uuid4()
        conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body,proactive_scope) VALUES (%s,%s,%s,%s,'outbound',%s,%s,%s)",(tenant,account,conversation,mid,key,body,scope if proactive else None))
        conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(tenant,mid))
        from backend.audit import _append
        _append(conn,user,tenant,"message.send",mid)
        return mid


def send_proactive(pool,user,tenant,account,conversation,body,key,scope):
    return send_message(pool,user,tenant,account,conversation,body,key,proactive=True,scope=scope)


class ReplyConflict(ValueError): pass

def reactive_reply(pool,user,tenant,account,conversation,body,request_key):
    from uuid import uuid4
    from backend.audit import _append
    key=str(UUID(str(request_key)))
    if not isinstance(body,str) or not body.strip() or len(body)>4096 or "\x00" in body:
        raise ValueError("invalid message")
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        return _reactive_reply_locked(conn,user,tenant,account,conversation,body,key)


def _reactive_reply_locked(conn,user,tenant,account,conversation,body,request_key):
    from uuid import uuid4
    from backend.audit import _append
    key=str(UUID(str(request_key)))
    if not isinstance(body,str) or not body.strip() or len(body)>4096 or "\x00" in body:
        raise ValueError("invalid message")
    if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active FOR SHARE",(tenant,account)).fetchone():
        raise AccessDenied("account unavailable")
    if not conn.execute("SELECT 1 FROM conversation WHERE tenant_id=%s AND account_id=%s AND id=%s FOR SHARE",(tenant,account,conversation)).fetchone():
        raise AccessDenied("conversation unavailable")
    mid=uuid4()
    row=conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body)
      VALUES (%s,%s,%s,%s,'outbound',%s,%s)
      ON CONFLICT(tenant_id,account_id,direction,idempotency_key) DO NOTHING RETURNING id""",(tenant,account,conversation,mid,key,body)).fetchone()
    if not row:
        old=conn.execute("SELECT id,conversation_id,body,proactive_scope FROM message WHERE tenant_id=%s AND account_id=%s AND direction='outbound' AND idempotency_key=%s",(tenant,account,key)).fetchone()
        if old[1:]!=(UUID(str(conversation)),body,None):raise ReplyConflict("request conflict")
        return old[0],False
    conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(tenant,mid))
    _append(conn,user,tenant,"message.send",mid,request_id=UUID(key))
    return mid,True
