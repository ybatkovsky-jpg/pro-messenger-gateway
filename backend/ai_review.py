"""Human review only; never exposed as a model tool."""
import hashlib
from uuid import UUID,uuid4
from backend.auth import _authorized_transaction
from backend.ai_agent import AgentDenied
from backend.audit import _append

def review(pool,user,tenant,account,draft,body_hash,request_key,decision):
    user,tenant,account,draft,request_key=map(lambda x:UUID(str(x)),(user,tenant,account,draft,request_key))
    if decision not in ("approved","rejected"):raise AgentDenied("invalid decision")
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        row=conn.execute("""SELECT d.body,d.body_hash,r.conversation_id,r.generation,r.status,a.generation,a.active
            FROM ai_draft d JOIN ai_run r ON r.tenant_id=d.tenant_id AND r.id=d.run_id
            JOIN channel_account a ON a.tenant_id=r.tenant_id AND a.id=r.account_id
            WHERE d.tenant_id=%s AND d.id=%s AND r.account_id=%s FOR UPDATE OF r FOR SHARE OF a""",(tenant,draft,account)).fetchone()
        if not row:raise AgentDenied("draft unavailable")
        body,digest,conversation,generation,status,current,active=row
        if digest!=body_hash or hashlib.sha256(body.encode()).hexdigest()!=digest:raise AgentDenied("draft version mismatch")
        conn.execute("SELECT pg_advisory_xact_lock(718202609,hashtext(%s))",(str(tenant),))
        old=conn.execute("SELECT draft_id,actor_id,decision,body_hash,message_id FROM ai_review WHERE tenant_id=%s AND request_key=%s",(tenant,request_key)).fetchone()
        if old:
            if old[:4]!=(draft,user,decision,digest):raise AgentDenied("review conflict")
            return old[4],False
        if conn.execute("SELECT 1 FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(tenant,draft)).fetchone():raise AgentDenied("already reviewed")
        mid=None
        if decision=="approved":
            if not active or generation!=current or status!="drafted":raise AgentDenied("draft unavailable")
            if not conn.execute("SELECT 1 FROM ai_policy WHERE tenant_id=%s AND enabled FOR SHARE",(tenant,)).fetchone():raise AgentDenied("agent disabled")
            conn.execute("""INSERT INTO ai_conversation_control(tenant_id,account_id,conversation_id) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING""",(tenant,account,conversation))
            flags=conn.execute("SELECT opted_out,handed_off FROM ai_conversation_control WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s FOR UPDATE",(tenant,account,conversation)).fetchone()
            if any(flags):raise AgentDenied("conversation blocked")
            mid=uuid4()
            conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body)
                VALUES (%s,%s,%s,%s,'outbound',%s,%s)""",(tenant,account,conversation,mid,"ai:"+str(draft),body))
            conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(tenant,mid))
            _append(conn,user,tenant,"message.send",mid,request_id=request_key)
        conn.execute("INSERT INTO ai_review(tenant_id,draft_id,actor_id,request_key,decision,body_hash,message_id) VALUES (%s,%s,%s,%s,%s,%s,%s)",(tenant,draft,user,request_key,decision,digest,mid))
        return mid,True
