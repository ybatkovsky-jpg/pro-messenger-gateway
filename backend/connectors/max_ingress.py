import hashlib,hmac,json
from uuid import UUID,uuid4
from fastapi import APIRouter,Request,HTTPException
from starlette.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb
from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append
from backend.connectors.max import normalize

router=APIRouter()

def ingest(pool,opaque,secret,payload):
    with pool.connection() as conn:
        row=conn.execute("SELECT * FROM resolve_max_installation(%s)",(opaque,)).fetchone()
    if not row:raise HTTPException(404,"installation not found")
    tenant,account,user,digest,bot=row
    if not hmac.compare_digest(bytes(digest),hashlib.sha256(secret.encode()).digest()):
        raise HTTPException(403,"invalid secret")
    item=normalize(payload,bot)
    if item is None:return "ignored"
    key=item[0]
    fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    with _authorized_transaction(pool,user,tenant,"queue.receive") as conn:
        if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active AND provider='max' FOR SHARE",(tenant,account)).fetchone():
            raise AccessDenied("revoked")
        row=conn.execute("""INSERT INTO inbox_event(tenant_id,id,account_id,provider,event_key,payload,payload_hash,max_webhook)
          VALUES (%s,%s,%s,'max',%s,%s,%s,true) ON CONFLICT(tenant_id,account_id,provider,event_key) DO NOTHING RETURNING id""",(tenant,uuid4(),account,key,Jsonb(payload),fingerprint)).fetchone()
        if row:
            _append(conn,user,tenant,"queue.receive",row[0])
            return "accepted"
        row=conn.execute("SELECT id,payload_hash FROM inbox_event WHERE tenant_id=%s AND account_id=%s AND provider='max' AND event_key=%s FOR UPDATE",(tenant,account,key)).fetchone()
        if row[1]!=fingerprint:
            conn.execute("INSERT INTO max_conflict(tenant_id,account_id,event_key,payload_hash) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",(tenant,account,key,fingerprint))
            conn.execute("UPDATE inbox_event SET status='failed' WHERE tenant_id=%s AND id=%s AND status='pending'",(tenant,row[0]))
            _append(conn,user,tenant,"queue.receive",row[0],result="failed")
            return "conflict"
        return "duplicate"

@router.post("/v1/webhooks/max/{opaque}")
async def webhook(opaque:str,request:Request):
    pool=getattr(request.app.state,"max_webhook_pool",None)
    if pool is None:raise HTTPException(503,"webhook unavailable")
    try:opaque=UUID(opaque)
    except ValueError:raise HTTPException(404,"installation not found") from None
    secrets=request.headers.getlist("X-Max-Bot-Api-Secret")
    if len(secrets)!=1:raise HTTPException(403,"invalid secret")
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>1048576:raise HTTPException(413,"body too large")
        body.extend(chunk)
    try:
        result=await run_in_threadpool(ingest,pool,opaque,secrets[0],json.loads(body))
    except AccessDenied:raise HTTPException(404,"installation not found") from None
    except (ValueError,TypeError,RecursionError):raise HTTPException(400,"invalid update") from None
    if result=="conflict":raise HTTPException(409,"update conflict")
    return {"status":result}
