from uuid import UUID,uuid4
from backend.auth import _authorized_transaction

ACTIONS=frozenset({"credential.store","credential.rotate","credential.read","queue.receive","queue.process","message.send","account.manage","consent.grant","consent.revoke","crm.request","crm.sync","ai.start","ai.draft","ai.tool","ai.review","ai.edit","ai.control"})
RESULTS=frozenset({"success","denied","failed"})

def _validate(user,tenant,action,target_id,result,request_id):
    if not isinstance(action,str) or action not in ACTIONS or not isinstance(result,str) or result not in RESULTS:
        raise ValueError("invalid audit metadata")
    try:
        return tuple(UUID(str(v)) for v in (user,tenant,target_id,request_id))
    except (ValueError,TypeError,AttributeError):
        raise ValueError("invalid audit metadata") from None

def _append(conn,user,tenant,action,target_id,result="success",request_id=None):
    user,tenant,target_id,request_id=_validate(user,tenant,action,target_id,result,uuid4() if request_id is None else request_id)
    event=uuid4()
    conn.execute("INSERT INTO audit_event(tenant_id,id,actor_id,action,target_id,result,request_id) VALUES (%s,%s,%s,%s,%s,%s,%s)",(tenant,event,user,action,target_id,result,request_id))
    return event

def record(pool,user,tenant,action,target_id,result,request_id):
    user,tenant,target_id,request_id=_validate(user,tenant,action,target_id,result,request_id)
    with _authorized_transaction(pool,user,tenant,"audit.write") as conn:
        return _append(conn,user,tenant,action,target_id,result,request_id)

def read(pool,user,tenant):
    with _authorized_transaction(pool,user,tenant,"audit.read") as conn:
        return conn.execute("SELECT id,actor_id,action,target_id,result,request_id,created_at FROM audit_event WHERE tenant_id=%s ORDER BY created_at,id",(tenant,)).fetchall()
