from uuid import uuid4
import httpx
from backend.auth import _authorized_transaction
from backend.audit import _append
from backend.connectors.bitrix_lines import _token
from backend.connectors.bitrix import BitrixError

def work_once(pool,user,tenant,installation,ring,client):
    lease=uuid4()
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        conn.execute("""UPDATE bitrix_receipt q SET status='uncertain',lease_token=NULL,lease_expires_at=NULL FROM bitrix_reply r
            WHERE q.tenant_id=%s AND r.tenant_id=q.tenant_id AND r.message_id=q.message_id AND r.installation_id=%s
            AND q.status='processing' AND q.lease_expires_at<=clock_timestamp()""",(tenant,installation))
        row=conn.execute("""SELECT q.message_id,q.attempts,r.binding_id,r.line_id,r.connector_id,r.external_chat_id,r.im_chat_id,r.im_message_id,o.provider_message_id,o.accepted_at
            FROM bitrix_receipt q JOIN bitrix_reply r ON r.tenant_id=q.tenant_id AND r.message_id=q.message_id
            JOIN outbox o ON o.tenant_id=q.tenant_id AND o.message_id=q.message_id
            JOIN bitrix_installation i ON i.tenant_id=r.tenant_id AND i.id=r.installation_id
            JOIN bitrix_line b ON b.tenant_id=r.tenant_id AND b.id=r.binding_id AND b.installation_id=i.id
            WHERE q.tenant_id=%s AND i.id=%s AND i.status='active' AND b.active AND b.enabled AND b.line_id=r.line_id AND b.connector_id=r.connector_id
            AND q.status='pending' AND q.attempts<5 AND q.next_attempt_at<=clock_timestamp()
            AND o.status='accepted' AND o.provider_message_id IS NOT NULL AND o.accepted_at IS NOT NULL
            ORDER BY q.next_attempt_at,q.message_id LIMIT 1 FOR UPDATE OF q SKIP LOCKED""",(tenant,installation)).fetchone()
        if not row:return False
        mid,attempt,binding,line,connector,chat,im_chat,im_message,provider_id,accepted=row
        conn.execute("UPDATE bitrix_receipt SET status='processing',attempts=attempts+1,lease_token=%s,lease_expires_at=clock_timestamp()+interval '60 seconds' WHERE tenant_id=%s AND message_id=%s",(lease,tenant,mid))
        _append(conn,user,tenant,"queue.process",mid)
    def valid(conn,nonce):
        return conn.execute("""SELECT 1 FROM bitrix_receipt q JOIN bitrix_installation i ON i.tenant_id=q.tenant_id
            JOIN bitrix_line b ON b.tenant_id=i.tenant_id AND b.installation_id=i.id
            WHERE q.tenant_id=%s AND q.message_id=%s AND q.lease_token=%s AND q.status='processing' AND q.lease_expires_at>clock_timestamp()
            AND i.id=%s AND i.status='active' AND i.nonce=%s AND i.refresh_reservation IS NULL
            AND b.id=%s AND b.enabled AND b.active AND b.line_id=%s AND b.connector_id=%s FOR SHARE OF i,b""",(tenant,mid,lease,installation,nonce,binding,line,connector)).fetchone()
    nonce=None
    delay=0
    try:
        token,nonce=_token(pool,user,tenant,installation,ring,client)
        with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
            ready=valid(conn,nonce)
        if not ready:outcome="retry"
        else:
            payload={"CONNECTOR":connector,"LINE":line,"MESSAGES":[{"im":{"chat_id":im_chat,"message_id":im_message},"message":{"id":[provider_id],"date":int(accepted.timestamp())},"chat":{"id":chat}}]}
            with httpx.Client(transport=client._transport,timeout=10,follow_redirects=False,trust_env=False) as http:
                response=http.post("https://"+client.domain+"/rest/imconnector.send.status.delivery",json={**payload,"auth":token})
            code=response.status_code
            if code==429 or 500<=code<=599:
                raw=response.headers.get("Retry-After","0")
                delay=min(86400,int(raw)) if raw.isascii() and raw.isdigit() and len(raw)<=8 else 0
                outcome="retry"
            elif 400<=code<500 and code!=408:outcome="failed"
            elif code==200 and response.json().get("result",{}).get("SUCCESS") is True:outcome="accepted"
            else:outcome="uncertain"
    except BitrixError:outcome="retry"
    except Exception:outcome="uncertain"
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        if nonce is not None and not valid(conn,nonce):outcome="uncertain"
        status=("pending" if attempt+1<5 else "failed") if outcome=="retry" else outcome
        changed=conn.execute("""UPDATE bitrix_receipt SET status=%s,lease_token=NULL,lease_expires_at=NULL,next_attempt_at=clock_timestamp()+make_interval(secs=>%s)
            WHERE tenant_id=%s AND message_id=%s AND lease_token=%s AND status='processing' AND lease_expires_at>clock_timestamp() RETURNING message_id""",(status,max(delay,2**(attempt+1)),tenant,mid,lease)).fetchone()
        if changed:_append(conn,user,tenant,"queue.process",mid,result="success" if status=="accepted" else "failed")
    return True
