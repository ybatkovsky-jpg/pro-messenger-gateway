import hashlib
import hmac
import json
from datetime import datetime,timezone
from uuid import UUID,uuid4
from fastapi import APIRouter,Request,HTTPException
from starlette.concurrency import run_in_threadpool
from backend.queue import receive,PayloadConflict
from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append

router=APIRouter()
MAX_BODY=1024*1024

def _normalize(payload,bot_id=None):
    if not isinstance(payload,dict):
        raise ValueError("invalid update")
    m=payload.get("message")
    if not isinstance(m,dict) or not isinstance(m.get("text"),str):
        return None
    sender=m.get("from")
    chat=m.get("chat")
    if not isinstance(sender,dict) or not isinstance(chat,dict):
        raise ValueError("invalid message")
    if sender.get("is_bot") is True or sender.get("id")==bot_id:
        return None
    values=(payload.get("update_id"),m.get("message_id"),sender.get("id"),chat.get("id"),m.get("date"))
    if any(type(v)!=int or not -(2**63)<=v<2**63 for v in values):
        raise ValueError("invalid message")
    update,mid,uid,cid,date=values
    if update<0 or mid<=0 or uid<=0 or cid==0 or date<0:
        raise ValueError("invalid message")
    try:
        sent=datetime.fromtimestamp(date,timezone.utc)
    except (ValueError,OverflowError,OSError):
        raise ValueError("invalid message") from None
    return str(update),str(mid),str(uid),str(cid),sent,m["text"]

def _resolve(pool,opaque,secret):
    with pool.connection() as conn:
        row=conn.execute("SELECT * FROM resolve_telegram_installation(%s)",(opaque,)).fetchone()
    if not row:
        raise HTTPException(404,"installation not found")
    tenant,account,user,digest,bot_id=row
    if not hmac.compare_digest(bytes(digest),hashlib.sha256(secret.encode()).digest()):
        raise HTTPException(403,"invalid webhook secret")
    return tenant,account,user,bot_id

def _ingest(pool,binding,payload):
    tenant,account,user,bot_id=binding
    try:
        normalized=_normalize(payload,bot_id)
        if normalized is None:
            return {"status":"ignored"}
        _,created=receive(pool,user,tenant,account,"telegram",normalized[0],payload,telegram_webhook=True)
    except AccessDenied:
        raise HTTPException(404,"installation not found") from None
    except PayloadConflict:
        raise HTTPException(409,"update conflict") from None
    except (ValueError,TypeError):
        raise HTTPException(400,"invalid update") from None
    return {"status":"accepted" if created else "duplicate"}

@router.post("/v1/webhooks/telegram/{opaque_installation}")
async def webhook(opaque_installation:str,request:Request):
    try:
        opaque=UUID(opaque_installation)
    except ValueError:
        raise HTTPException(404,"installation not found") from None
    pool=getattr(request.app.state,"webhook_pool",None)
    if pool is None:
        raise HTTPException(503,"webhook unavailable")
    binding=await run_in_threadpool(_resolve,pool,opaque,request.headers.get("X-Telegram-Bot-Api-Secret-Token",""))
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>MAX_BODY:
            raise HTTPException(413,"body too large")
        body.extend(chunk)
    try:
        payload=json.loads(body)
    except (ValueError,UnicodeError,RecursionError):
        raise HTTPException(400,"invalid JSON") from None
    return await run_in_threadpool(_ingest,pool,binding,payload)

def materialize_telegram(pool,user,tenant,event):
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        row=conn.execute("""SELECT account_id,payload FROM inbox_event WHERE tenant_id=%s AND id=%s
            AND provider='telegram' AND telegram_webhook AND status='pending' FOR UPDATE""",(tenant,event)).fetchone()
        if not row:
            return None
        return _materialize_locked(conn,user,tenant,event,row)

def process_pending_telegram(pool,user,tenant):
    """Process one pending webhook atomically; None means no available work."""
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        row=conn.execute("""SELECT id,account_id,payload FROM inbox_event WHERE tenant_id=%s
            AND provider='telegram' AND telegram_webhook AND status='pending'
            ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""",(tenant,)).fetchone()
        if not row:
            return None
        return _materialize_locked(conn,user,tenant,row[0],row[1:])

def _materialize_locked(conn,user,tenant,event,row):
    account,payload=row
    if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active FOR SHARE",(tenant,account)).fetchone():return None
    normalized=_normalize(payload)
    if normalized is None:
        raise ValueError("invalid stored update")
    _,provider_mid,sender,chat,sent,body=normalized
    conv=conn.execute("""INSERT INTO conversation(tenant_id,account_id,id,external_chat_id)
        VALUES (%s,%s,%s,%s) ON CONFLICT (tenant_id,account_id,external_chat_id) DO NOTHING RETURNING id""",(tenant,account,uuid4(),chat)).fetchone()
    if not conv:
        conv=conn.execute("SELECT id FROM conversation WHERE tenant_id=%s AND account_id=%s AND external_chat_id=%s",(tenant,account,chat)).fetchone()
    chat_type=payload["message"]["chat"].get("type")
    if chat_type in ("private","group","supergroup","channel"):
        conn.execute("UPDATE conversation SET telegram_chat_type=%s WHERE tenant_id=%s AND account_id=%s AND id=%s AND telegram_chat_type IS NULL",(chat_type,tenant,account,conv[0]))
    mid=uuid4()
    conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body,inbound_provider_message_id,inbound_sender_id,inbound_sent_at)
        VALUES (%s,%s,%s,%s,'inbound',%s,%s,%s,%s,%s)""",(tenant,account,conv[0],mid,str(event),body,provider_mid,sender,sent))
    conn.execute("INSERT INTO bitrix_delivery(tenant_id,message_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",(tenant,mid))
    conn.execute("UPDATE inbox_event SET status='materialized',attempts=attempts+1 WHERE tenant_id=%s AND id=%s",(tenant,event))
    _append(conn,user,tenant,"queue.process",mid)
    return mid
