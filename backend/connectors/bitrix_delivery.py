from uuid import uuid4
from backend.auth import _authorized_transaction
from backend.audit import _append

def claim(pool,user,tenant,installation):
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        expired=conn.execute("""UPDATE bitrix_delivery d SET status='uncertain',lease_token=NULL,lease_expires_at=NULL FROM bitrix_line b
            WHERE d.tenant_id=%s AND d.tenant_id=b.tenant_id AND d.binding_id=b.id AND b.installation_id=%s
            AND d.status='processing' AND d.lease_expires_at<=clock_timestamp() RETURNING d.message_id""",(tenant,installation)).fetchall()
        for (mid,) in expired:
            _append(conn,user,tenant,"queue.process",mid,result="failed")
        row=conn.execute("""SELECT d.message_id,b.id,b.line_id,b.connector_id,m.inbound_sender_id,c.external_chat_id,m.inbound_sent_at,m.body
            FROM bitrix_delivery d JOIN message m ON m.tenant_id=d.tenant_id AND m.id=d.message_id
            JOIN conversation c ON c.tenant_id=m.tenant_id AND c.account_id=m.account_id AND c.id=m.conversation_id
            JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id AND a.active
            JOIN bitrix_line b ON b.tenant_id=m.tenant_id AND b.account_id=m.account_id
            JOIN bitrix_installation i ON i.tenant_id=b.tenant_id AND i.id=b.installation_id
            WHERE d.tenant_id=%s AND i.id=%s AND i.status='active' AND b.enabled AND b.active
            AND m.direction='inbound' AND b.provider='telegram' AND d.status IN ('blocked','pending')
            AND d.attempts<5 AND d.next_attempt_at<=clock_timestamp()
            AND (d.binding_id IS NULL OR d.binding_id=b.id)
            AND (SELECT count(*) FROM bitrix_line x JOIN bitrix_installation y ON y.tenant_id=x.tenant_id AND y.id=x.installation_id
                 WHERE x.tenant_id=m.tenant_id AND x.account_id=m.account_id AND x.enabled AND x.active AND y.status='active')=1
            ORDER BY d.next_attempt_at,d.message_id LIMIT 1 FOR UPDATE OF d SKIP LOCKED""",(tenant,installation)).fetchone()
        if not row:
            return None
        lease=uuid4()
        conn.execute("""UPDATE bitrix_delivery SET status='processing',attempts=attempts+1,binding_id=%s,
            lease_token=%s,lease_expires_at=clock_timestamp()+interval '60 seconds' WHERE tenant_id=%s AND message_id=%s""",(row[1],lease,tenant,row[0]))
        _append(conn,user,tenant,"queue.process",row[0])
        return row,lease

def finish(pool,user,tenant,message,lease,outcome,retry_after=0,*,route=None):
    if outcome not in ("accepted","failed","uncertain","retry"):
        raise ValueError("invalid outcome")
    if type(retry_after)!=int or not 0<=retry_after<=86400:
        raise ValueError("invalid retry delay")
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        row=conn.execute("""SELECT attempts FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s
            AND status='processing' AND lease_token=%s AND lease_expires_at>clock_timestamp() FOR UPDATE""",(tenant,message,lease)).fetchone()
        if not row:
            return False
        if route is not None and not _route_valid(conn,tenant,message,lease,*route):
            outcome="uncertain"
        status=("pending" if row[0]<5 else "failed") if outcome=="retry" else outcome
        delay=max(retry_after,min(300,2**row[0])) if status=="pending" else 0
        changed=conn.execute("""UPDATE bitrix_delivery SET status=%s,lease_token=NULL,lease_expires_at=NULL,
            next_attempt_at=clock_timestamp()+make_interval(secs=>%s) WHERE tenant_id=%s AND message_id=%s
            AND lease_token=%s AND lease_expires_at>clock_timestamp() RETURNING message_id""",(status,delay,tenant,message,lease)).fetchone()
        if not changed:
            return False
        _append(conn,user,tenant,"queue.process",message,result="success" if status=="accepted" else "failed")
        return True


def _route_valid(conn,tenant,message,lease,installation,binding,line,connector,nonce):
    return conn.execute("""SELECT 1 FROM bitrix_delivery d
        JOIN message m ON m.tenant_id=d.tenant_id AND m.id=d.message_id
        JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id AND a.active
            JOIN bitrix_line b ON b.tenant_id=d.tenant_id AND b.id=d.binding_id AND b.account_id=m.account_id
        JOIN bitrix_installation i ON i.tenant_id=b.tenant_id AND i.id=b.installation_id
        WHERE d.tenant_id=%s AND d.message_id=%s AND d.lease_token=%s AND d.status='processing'
        AND d.lease_expires_at>clock_timestamp() AND i.id=%s AND b.id=%s AND b.line_id=%s AND b.connector_id=%s
        AND b.enabled AND b.active AND b.provider='telegram' AND m.direction='inbound'
        AND i.status='active' AND i.refresh_reservation IS NULL AND i.nonce=%s AND i.expires_at>clock_timestamp()
        AND (SELECT count(*) FROM bitrix_line x JOIN bitrix_installation y ON y.tenant_id=x.tenant_id AND y.id=x.installation_id
             WHERE x.tenant_id=m.tenant_id AND x.account_id=m.account_id AND x.enabled AND x.active AND y.status='active')=1
        FOR SHARE OF a,b,i""",(tenant,message,lease,installation,binding,line,connector,nonce)).fetchone() is not None

def work_once(pool,user,tenant,installation,ring,client):
    from backend.connectors.bitrix_lines import _token
    from backend.connectors.bitrix import BitrixError
    job=claim(pool,user,tenant,installation)
    if job is None:
        return False
    row,lease=job
    mid,binding,line,connector,sender,chat,sent,body=row
    try:
        token,nonce=_token(pool,user,tenant,installation,ring,client)
    except BitrixError:
        finish(pool,user,tenant,mid,lease,"retry")
        return True
    except Exception:
        finish(pool,user,tenant,mid,lease,"uncertain")
        return True
    route=(installation,binding,line,connector,nonce)
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        valid=_route_valid(conn,tenant,mid,lease,*route)
    if not valid:
        finish(pool,user,tenant,mid,lease,"retry")
        return True
    if not all(isinstance(v,str) and v for v in (sender,chat,body)) or sent is None:
        finish(pool,user,tenant,mid,lease,"failed")
        return True
    payload={"CONNECTOR":connector,"LINE":line,"MESSAGES":[{"user":{"id":sender},"chat":{"id":chat},"message":{"id":str(mid),"date":int(sent.timestamp()),"text":body,"disable_crm":"Y"}}]}
    outcome,delay=client.send_messages(token,payload)
    finish(pool,user,tenant,mid,lease,outcome,delay,route=route)
    return True
