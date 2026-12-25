"""Mock-only AI foundation. No external provider or send capability."""
from uuid import UUID,uuid4
import hashlib
from backend.auth import _authorized_transaction,AccessDenied

class AgentDenied(ValueError):pass



def denied_audit(action,target,permission):
    """Record authorized AI denials only after the domain transaction unwinds."""
    from functools import wraps
    from inspect import signature
    import logging
    def decorate(fn):
        sig=signature(fn)
        @wraps(fn)
        def wrapped(*args,**kwargs):
            try:
                return fn(*args,**kwargs)
            except AgentDenied:
                try:
                    values=sig.bind(*args,**kwargs).arguments
                    from backend.audit import _append
                    with _authorized_transaction(values["pool"],values["user"],values["tenant"],permission,values["account"]) as conn:
                        _append(conn,values["user"],values["tenant"],action,values[target],result="denied",request_id=values.get("request_key"))
                except Exception:
                    logging.getLogger(__name__).error("AI denial audit could not be persisted")
                raise
        return wrapped
    return decorate

def require_control(conn,tenant,account,conversation):
    conn.execute("INSERT INTO ai_conversation_control(tenant_id,account_id,conversation_id) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",(tenant,account,conversation))
    flags=conn.execute("SELECT opted_out,handed_off FROM ai_conversation_control WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s FOR UPDATE",(tenant,account,conversation)).fetchone()
    if any(flags):raise AgentDenied("conversation blocked")

@denied_audit('ai.start','conversation','message.send')
def start_run(pool,user,tenant,account,conversation,request_key):
    user,tenant,account,conversation,request_key=map(lambda x:UUID(str(x)),(user,tenant,account,conversation,request_key))
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202611,hashtext(%s))",(str(tenant),))
        if not conn.execute("SELECT lock_ai_controls(%s) AND lock_ai_policy()",(account,)).fetchone()[0]:raise AgentDenied("agent disabled")
        row=conn.execute("""SELECT a.generation,c.inbound_revision FROM channel_account a JOIN conversation c ON c.tenant_id=a.tenant_id AND c.account_id=a.id
            WHERE a.tenant_id=%s AND a.id=%s AND a.active AND c.id=%s FOR SHARE OF a,c""",(tenant,account,conversation)).fetchone()
        if not row:raise AccessDenied("conversation unavailable")
        require_control(conn,tenant,account,conversation)
        conn.execute("SELECT pg_advisory_xact_lock(718202608,hashtext(%s))",(str(tenant),))
        old=conn.execute("SELECT id,actor_id,account_id,conversation_id FROM ai_run WHERE tenant_id=%s AND request_key=%s",(tenant,request_key)).fetchone()
        if old:
            if old[1:]!=(user,account,conversation):raise AgentDenied("request conflict")
            return old[0],False
        conn.execute("UPDATE ai_run SET status='expired' WHERE tenant_id=%s AND status='running' AND deadline<=clock_timestamp()",(tenant,))
        if conn.execute("SELECT 1 FROM ai_run WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s AND status='running'",(tenant,account,conversation)).fetchone():raise AgentDenied("run already active")
        budget=conn.execute("""INSERT INTO ai_daily_budget(tenant_id,day,reserved_tokens) VALUES (%s,(clock_timestamp() AT TIME ZONE 'UTC')::date,9000)
            ON CONFLICT(tenant_id,day) DO UPDATE SET reserved_tokens=ai_daily_budget.reserved_tokens+9000
            WHERE ai_daily_budget.reserved_tokens<=91000 RETURNING reserved_tokens""",(tenant,)).fetchone()
        if not budget:raise AgentDenied("budget exhausted")
        run=uuid4()
        conn.execute("""INSERT INTO ai_run(tenant_id,id,account_id,conversation_id,actor_id,generation,request_key,status,deadline,inbound_revision)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'running',clock_timestamp()+interval '30 seconds',%s)""",(tenant,run,account,conversation,user,row[0],request_key,row[1]))
        from backend.audit import _append
        _append(conn,user,tenant,"ai.start",run,request_id=request_key)
        return run,True

class MockProvider:
    """Fixed local response; no input data leaves the process."""
    def draft(self):
        return {"action":"draft","body":"Спасибо за обращение. Специалист уточнит детали."}

@denied_audit('ai.draft','run','message.send')
def mock_draft(pool,user,tenant,account,run,provider):
    if type(provider) is not MockProvider:raise AgentDenied("mock provider required")
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202611,hashtext(%s))",(str(tenant),))
        if not conn.execute("SELECT lock_ai_controls(%s) AND lock_ai_policy()",(account,)).fetchone()[0]:raise AgentDenied("agent disabled")
        row=conn.execute("""SELECT r.conversation_id FROM ai_run r JOIN channel_account a ON a.tenant_id=r.tenant_id AND a.id=r.account_id
            WHERE r.tenant_id=%s AND r.id=%s AND r.account_id=%s AND r.actor_id=%s AND r.status='running'
            AND r.deadline>clock_timestamp() AND r.model_calls=0 AND a.active AND a.generation=r.generation FOR SHARE OF a""",(tenant,run,account,user)).fetchone()
        if not row:raise AgentDenied("run unavailable")
        require_control(conn,tenant,account,row[0])
        changed=conn.execute("UPDATE ai_run SET model_calls=1,status='drafted' WHERE tenant_id=%s AND id=%s AND status='running' AND model_calls=0 AND deadline>clock_timestamp() RETURNING id",(tenant,run)).fetchone()
        if not changed:raise AgentDenied("run unavailable")
        from backend.ai_boundary import validate_output
        output=validate_output(provider.draft())
        if output['action']=='handoff':
            conn.execute("UPDATE ai_conversation_control SET handed_off=true WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s",(tenant,account,row[0]))
            conn.execute("UPDATE ai_run SET status='handed_off' WHERE tenant_id=%s AND id=%s",(tenant,run))
            from backend.audit import _append
            _append(conn,user,tenant,"ai.draft",run)
            return None
        body=output['body']
        draft=uuid4()
        conn.execute("INSERT INTO ai_draft(tenant_id,id,run_id,version,body,body_hash) VALUES (%s,%s,%s,1,%s,%s)",(tenant,draft,run,body,hashlib.sha256(body.encode()).hexdigest()))
        from backend.audit import _append
        _append(conn,user,tenant,"ai.draft",draft)
        return draft
