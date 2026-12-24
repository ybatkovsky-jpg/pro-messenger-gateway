import hashlib
import hmac
import json
import re
from urllib.parse import parse_qsl,urlsplit
from uuid import uuid4
from fastapi import APIRouter,Request,HTTPException
from starlette.concurrency import run_in_threadpool
from backend.auth import _authorized_transaction
from backend.audit import _append
from backend.connectors.bitrix import BitrixError
from backend.connectors.bitrix_lines import _token

router=APIRouter()
EVENT="ONIMCONNECTORMESSAGEADD"

def subscribe(pool,user,service,tenant,installation,ring,client,handler):
    url=urlsplit(handler)
    if url.scheme!="https" or not url.hostname or "." not in url.hostname or url.username or url.password or url.query or url.fragment or url.path!="/bitrix/handler":
        raise BitrixError("invalid handler configuration")
    reservation=uuid4()
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        if not conn.execute("SELECT 1 FROM bitrix_installation WHERE tenant_id=%s AND id=%s AND status='active' FOR SHARE",(tenant,installation)).fetchone():
            raise BitrixError("installation unavailable")
        row=conn.execute("""INSERT INTO bitrix_subscription(tenant_id,installation_id,handler_url,reservation)
            VALUES (%s,%s,%s,%s) ON CONFLICT (tenant_id,installation_id) DO UPDATE SET active=false,reservation=EXCLUDED.reservation
            WHERE bitrix_subscription.reservation IS NULL AND bitrix_subscription.handler_url=EXCLUDED.handler_url RETURNING installation_id""",(tenant,installation,handler,reservation)).fetchone()
        if not row:
            raise BitrixError("subscription unavailable")
    try:
        token,nonce=_token(pool,service,tenant,installation,ring,client)
        def present():
            rows=client.rest("event.get",token,{})
            if not isinstance(rows,list) or any(not isinstance(x,dict) or not isinstance(x.get("event"),str) for x in rows):
                raise BitrixError("invalid subscription list")
            return any(x["event"].upper()==EVENT and x.get("handler")==handler and str(x.get("offline"))=="0" for x in rows)
        if not present():
            try:
                if client.rest("event.bind",token,{"event":EVENT,"handler":handler,"event_type":"online"}) is not True:
                    raise BitrixError("subscription failed")
            except BitrixError:
                if not present():
                    raise
            if not present():
                raise BitrixError("subscription not confirmed")
        with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
            row=conn.execute("""UPDATE bitrix_subscription s SET active=true,reservation=NULL FROM bitrix_installation i
                WHERE s.tenant_id=%s AND s.installation_id=%s AND s.reservation=%s AND s.handler_url=%s
                AND i.tenant_id=s.tenant_id AND i.id=s.installation_id AND i.status='active'
                AND i.refresh_reservation IS NULL AND i.nonce=%s RETURNING s.installation_id""",(tenant,installation,reservation,handler,nonce)).fetchone()
            if not row:
                raise BitrixError("subscription changed")
            _append(conn,user,tenant,"account.manage",installation)
        return True
    finally:
        with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
            conn.execute("UPDATE bitrix_subscription SET reservation=NULL WHERE tenant_id=%s AND installation_id=%s AND reservation=%s",(tenant,installation,reservation))

def _positive(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}",value) or int(value)>=2**63:
        raise BitrixError("invalid event")
    return int(value)

def parse_event(body):
    if re.search(rb"%(?![0-9a-fA-F]{2})",body):
        raise BitrixError("invalid event")
    pairs=parse_qsl(body.decode("utf-8"),strict_parsing=True,keep_blank_values=True,max_num_fields=1000,errors="strict")
    fields=dict(pairs)
    if len(fields)!=len(pairs) or fields.get("event")!=EVENT:
        raise BitrixError("invalid event")
    _positive(fields["event_handler_id"])
    _positive(fields["ts"])
    auth={}
    items={}
    for key,value in pairs:
        if key in {"event","event_handler_id","ts","data[CONNECTOR]","data[LINE]"}:
            continue
        match=re.fullmatch(r"auth\[(domain|member_id|application_token|client_endpoint|server_endpoint|scope|status|user_id|access_token|refresh_token|expires|expires_in)\]",key)
        if match:
            auth[match[1]]=value
            continue
        match=re.fullmatch(r"data\[MESSAGES\]\[(0|[1-9][0-9]?)\]\[(im|message|chat)\]\[(chat_id|message_id|user_id|text|id)\]",key)
        if not match:
            raise BitrixError("unsupported event field")
        items.setdefault(int(match[1]),{})[(match[2],match[3])]=value
    if not items or sorted(items)!=list(range(len(items))) or len(items)>50:
        raise BitrixError("invalid event batch")
    connector=fields["data[CONNECTOR]"]
    if not re.fullmatch(r"[a-z0-9_]{1,128}",connector):
        raise BitrixError("invalid connector")
    line=_positive(fields["data[LINE]"])
    normalized=[]
    for item in items.values():
        if set(item)!={("im","chat_id"),("im","message_id"),("message","user_id"),("message","text"),("chat","id")}:
            raise BitrixError("unsupported message")
        text=item["message","text"]
        chat=item["chat","id"]
        if not text.strip() or len(text)>4096 or "\x00" in text or not re.fullmatch(r"-?[1-9][0-9]{0,19}",chat):
            raise BitrixError("invalid message")
        normalized.append((_positive(item["im","chat_id"]),_positive(item["im","message_id"]),_positive(item["message","user_id"]),chat,text))
    return auth,connector,line,normalized

def receive_replies(pool,service,tenant,installation,ring,client,handler,parsed):
    auth,connector,line,items=parsed
    with _authorized_transaction(pool,service,tenant,"queue.receive") as conn:
        row=conn.execute("""SELECT i.domain,i.member_id,i.client_id,i.key_version,i.nonce,i.ciphertext
            FROM bitrix_installation i JOIN bitrix_subscription s ON s.tenant_id=i.tenant_id AND s.installation_id=i.id
            WHERE i.tenant_id=%s AND i.id=%s AND i.status='active' AND s.active AND s.handler_url=%s FOR SHARE OF i,s""",(tenant,installation,handler)).fetchone()
        if not row or row[:3]!=(client.domain,client.member_id,client.client_id):
            raise BitrixError("event rejected")
        secret=json.loads(ring.decrypt(tenant,installation,"bitrix24",*row[3:]))["application_token"]
        if auth.get("domain")!=row[0] or auth.get("member_id")!=row[1] or auth.get("client_endpoint")!="https://"+row[0]+"/rest/" or auth.get("server_endpoint") not in {"https://oauth.bitrix.info/rest/","https://oauth.bitrix24.tech/rest/"} or not hmac.compare_digest(secret.encode(),auth.get("application_token","").encode()):
            raise BitrixError("event rejected")
        route=conn.execute("""SELECT b.account_id,b.id FROM bitrix_line b JOIN channel_account a ON a.tenant_id=b.tenant_id AND a.id=b.account_id AND a.active WHERE b.tenant_id=%s AND b.installation_id=%s AND b.line_id=%s AND b.connector_id=%s
            AND b.provider='telegram' AND b.enabled AND b.active FOR SHARE OF a,b""",(tenant,installation,line,connector)).fetchone()
        if not route:
            raise BitrixError("event rejected")
        account=route[0]
        for im_chat,im_message,author,chat,body in items:
            conv=conn.execute("SELECT id FROM conversation WHERE tenant_id=%s AND account_id=%s AND external_chat_id=%s FOR SHARE",(tenant,account,chat)).fetchone()
            if not conv:
                raise BitrixError("event rejected")
            digest=hashlib.sha256(json.dumps([connector,line,author,chat,body],ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
            mid=uuid4()
            inserted=conn.execute("""INSERT INTO bitrix_reply(tenant_id,installation_id,im_chat_id,im_message_id,payload_hash,message_id,binding_id,line_id,connector_id,external_chat_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING message_id""",(tenant,installation,im_chat,im_message,digest,mid,route[1],line,connector,chat)).fetchone()
            if not inserted:
                old=conn.execute("SELECT payload_hash FROM bitrix_reply WHERE tenant_id=%s AND installation_id=%s AND im_chat_id=%s AND im_message_id=%s",(tenant,installation,im_chat,im_message)).fetchone()
                if not old or old[0]!=digest:
                    raise BitrixError("event conflict")
                continue
            key=f"bitrix:{installation}:{im_chat}:{im_message}"
            conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'outbound',%s,%s)",(tenant,account,conv[0],mid,key,body))
            conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(tenant,mid))
            _append(conn,service,tenant,"queue.receive",mid)

@router.post("/bitrix/handler")
async def handler_endpoint(request:Request):
    config=getattr(request.app.state,"bitrix_reply_config",None)
    if config is None:
        raise HTTPException(503,"handler unavailable")
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
        raise HTTPException(400,"invalid event")
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>262144:
            raise HTTPException(413,"body too large")
        body.extend(chunk)
    try:
        parsed=parse_event(bytes(body))
        await run_in_threadpool(receive_replies,*config,parsed)
    except Exception:
        raise HTTPException(403,"event rejected") from None
    return {"status":"ok"}
