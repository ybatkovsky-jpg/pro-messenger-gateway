"""Human review only; never exposed as a model tool."""
import hashlib
from uuid import UUID,uuid4
from backend.auth import _authorized_transaction
from backend.ai_agent import AgentDenied
from backend.audit import _append
from backend.ai_agent import denied_audit

@denied_audit('ai.review','draft','message.send')
def review(pool,user,tenant,account,draft,body_hash,request_key,decision):
    user,tenant,account,draft,request_key=map(lambda x:UUID(str(x)),(user,tenant,account,draft,request_key))
    if decision not in ("approved","rejected"):raise AgentDenied("invalid decision")
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202611,hashtext(%s))",(str(tenant),))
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
        if conn.execute("""SELECT 1 FROM ai_draft d JOIN ai_draft newer ON newer.tenant_id=d.tenant_id AND newer.run_id=d.run_id AND newer.version>d.version WHERE d.tenant_id=%s AND d.id=%s""",(tenant,draft)).fetchone():raise AgentDenied("stale draft version")
        mid=None
        if decision=="approved":
            if not active or generation!=current or status!="drafted":raise AgentDenied("draft unavailable")
            if not conn.execute("SELECT lock_ai_controls(%s) AND lock_ai_policy()",(account,)).fetchone()[0]:raise AgentDenied("agent disabled")
            conn.execute("""INSERT INTO ai_conversation_control(tenant_id,account_id,conversation_id) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING""",(tenant,account,conversation))
            flags=conn.execute("SELECT opted_out,handed_off FROM ai_conversation_control WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s FOR UPDATE",(tenant,account,conversation)).fetchone()
            if any(flags):raise AgentDenied("conversation blocked")
            fresh=conn.execute("""SELECT c.inbound_revision,r.inbound_revision FROM conversation c JOIN ai_run r ON r.tenant_id=c.tenant_id AND r.account_id=c.account_id AND r.conversation_id=c.id JOIN ai_draft d ON d.tenant_id=r.tenant_id AND d.run_id=r.id WHERE c.tenant_id=%s AND c.account_id=%s AND c.id=%s AND d.id=%s FOR SHARE OF c""",(tenant,account,conversation,draft)).fetchone()
            if not fresh or fresh[1] is None or fresh[0]!=fresh[1]:raise AgentDenied("stale conversation context")
            from backend.auth import _reactive_reply_locked
            mid,created=_reactive_reply_locked(conn,user,tenant,account,conversation,body,draft)
            if not created:raise AgentDenied("reply identity conflict")
        conn.execute("INSERT INTO ai_review(tenant_id,draft_id,actor_id,request_key,decision,body_hash,message_id) VALUES (%s,%s,%s,%s,%s,%s,%s)",(tenant,draft,user,request_key,decision,digest,mid))
        _append(conn,user,tenant,"ai.review",draft,request_id=request_key)
        return mid,True


@denied_audit('ai.control','conversation','message.send')
def set_control(pool,user,tenant,account,conversation,*,opt_out=None,handoff=None):
    if (opt_out is None and handoff is None) or any(v is not None and type(v) is not bool for v in (opt_out,handoff)):
        raise AgentDenied("invalid control")
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202611,hashtext(%s))",(str(tenant),))
        if not conn.execute("""SELECT 1 FROM conversation c JOIN channel_account a ON a.tenant_id=c.tenant_id AND a.id=c.account_id
            WHERE c.tenant_id=%s AND c.account_id=%s AND c.id=%s AND a.active FOR SHARE OF a""",(tenant,account,conversation)).fetchone():
            raise AgentDenied("conversation unavailable")
        conn.execute("""INSERT INTO ai_conversation_control(tenant_id,account_id,conversation_id,opted_out,handed_off)
            VALUES (%s,%s,%s,COALESCE(%s,false),COALESCE(%s,false))
            ON CONFLICT(tenant_id,account_id,conversation_id) DO UPDATE SET
            opted_out=COALESCE(%s,ai_conversation_control.opted_out),
            handed_off=COALESCE(%s,ai_conversation_control.handed_off)""",(tenant,account,conversation,opt_out,handoff,opt_out,handoff))
        if opt_out is True or handoff is True:
            # Cancel only AI-approved replies not yet claimed. In-flight HTTP cannot be recalled.
            cancelled=conn.execute("""UPDATE outbox o SET status='failed',last_error='ai conversation blocked'
                FROM ai_review v JOIN ai_draft d ON d.tenant_id=v.tenant_id AND d.id=v.draft_id
                JOIN ai_run r ON r.tenant_id=d.tenant_id AND r.id=d.run_id
                WHERE o.tenant_id=v.tenant_id AND o.message_id=v.message_id
                AND o.tenant_id=%s AND r.account_id=%s AND r.conversation_id=%s
                AND v.decision='approved' AND o.status='pending' RETURNING o.message_id""",
                (tenant,account,conversation)).fetchall()
            for (mid,) in cancelled:
                _append(conn,user,tenant,"queue.process",mid)
        _append(conn,user,tenant,"ai.control",conversation)
        return True


@denied_audit('ai.edit','draft','message.send')
def edit_draft(pool,user,tenant,account,draft,body):
    if type(body) is not str or not body.strip() or len(body)>4096 or "\x00" in body:raise AgentDenied("invalid draft")
    with _authorized_transaction(pool,user,tenant,"message.send",account) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202611,hashtext(%s))",(str(tenant),))
        row=conn.execute("""SELECT d.run_id,d.version,r.conversation_id FROM ai_draft d JOIN ai_run r ON r.tenant_id=d.tenant_id AND r.id=d.run_id
            JOIN channel_account a ON a.tenant_id=r.tenant_id AND a.id=r.account_id
            WHERE d.tenant_id=%s AND d.id=%s AND r.account_id=%s AND r.status='drafted' AND a.active AND a.generation=r.generation
            FOR UPDATE OF r FOR SHARE OF a""",(tenant,draft,account)).fetchone()
        if not row:raise AgentDenied("draft unavailable")
        if not conn.execute("SELECT lock_ai_controls(%s) AND lock_ai_policy()",(account,)).fetchone()[0]:raise AgentDenied("agent disabled")
        run,version,conversation=row
        if conn.execute("SELECT 1 FROM ai_draft d JOIN ai_review v ON v.tenant_id=d.tenant_id AND v.draft_id=d.id WHERE d.tenant_id=%s AND d.run_id=%s",(tenant,run)).fetchone():raise AgentDenied("already reviewed")
        if conn.execute("SELECT max(version) FROM ai_draft WHERE tenant_id=%s AND run_id=%s",(tenant,run)).fetchone()[0]!=version:raise AgentDenied("stale draft version")
        from backend.ai_agent import require_control
        require_control(conn,tenant,account,conversation)
        new=uuid4()
        digest=hashlib.sha256(body.encode()).hexdigest()
        conn.execute("INSERT INTO ai_draft(tenant_id,id,run_id,version,body,body_hash) VALUES (%s,%s,%s,%s,%s,%s)",(tenant,new,run,version+1,body,digest))
        _append(conn,user,tenant,"ai.edit",new)
        return new,digest
