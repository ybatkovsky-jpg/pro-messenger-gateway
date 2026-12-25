"""Fail-closed mock boundary; never passes raw customer text to a provider."""
from backend.ai_agent import AgentDenied,require_control,denied_audit
from backend.auth import _authorized_transaction

SAFE_DRAFT="Спасибо за обращение. Специалист уточнит детали."
TOOLS=frozenset(("current_conversation","approved_knowledge"))

def validate_output(value):
    if type(value) is not dict or set(value)!={"action","body"}:
        raise AgentDenied("invalid model output")
    if value["action"]=="handoff" and value["body"] is None:
        return value
    if value["action"]!="draft" or value["body"]!=SAFE_DRAFT:
        raise AgentDenied("invalid model output")
    return value

@denied_audit('ai.tool','run','conversation.read')
def read_tool(pool,user,tenant,account,run,name,args):
    if type(name) is not str or name not in TOOLS or type(args) is not dict or args:
        raise AgentDenied("tool denied")
    with _authorized_transaction(pool,user,tenant,"conversation.read",account) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202611,hashtext(%s))",(str(tenant),))
        if not conn.execute("SELECT lock_ai_controls(%s) AND lock_ai_policy()",(account,)).fetchone()[0]:
            raise AgentDenied("agent disabled")
        row=conn.execute("""SELECT r.conversation_id FROM ai_run r JOIN channel_account a ON a.tenant_id=r.tenant_id AND a.id=r.account_id
            WHERE r.tenant_id=%s AND r.id=%s AND r.actor_id=%s AND r.account_id=%s AND r.status='running'
            AND r.deadline>clock_timestamp() AND a.active AND a.generation=r.generation FOR SHARE OF a""",(tenant,run,user,account)).fetchone()
        if not row:raise AgentDenied("run unavailable")
        require_control(conn,tenant,account,row[0])
        if not conn.execute("""UPDATE ai_run SET tool_calls=tool_calls+1 WHERE tenant_id=%s AND id=%s
            AND status='running' AND deadline>clock_timestamp() AND tool_calls<6 RETURNING id""",(tenant,run)).fetchone():
            raise AgentDenied("tool budget exhausted")
        from backend.audit import _append
        _append(conn,user,tenant,"ai.tool",run)
        if name=="approved_knowledge":
            return {"entries":[]} # No approved knowledge provisioned yet.
        count=conn.execute("SELECT count(*) FROM (SELECT 1 FROM message WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s LIMIT 20) m",(tenant,account,row[0])).fetchone()[0]
        return {"message_count":count} # Metadata only; raw PII deliberately excluded.
