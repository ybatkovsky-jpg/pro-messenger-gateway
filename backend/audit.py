from uuid import UUID,uuid4
from backend.auth import _authorized_transaction

def record(pool,user,tenant,action,target_id,result,request_id):
    with _authorized_transaction(pool,user,tenant,"audit.write") as conn:
        event=uuid4()
        conn.execute("INSERT INTO audit_event(tenant_id,id,actor_id,action,target_id,result,request_id) VALUES (%s,%s,%s,%s,%s,%s,%s)",(tenant,event,user,action,UUID(str(target_id)),result,UUID(str(request_id))))
        return event

def read(pool,user,tenant):
    with _authorized_transaction(pool,user,tenant,"audit.read") as conn:
        return conn.execute("SELECT id,actor_id,action,target_id,result,request_id,created_at FROM audit_event WHERE tenant_id=%s ORDER BY created_at,id",(tenant,)).fetchall()
