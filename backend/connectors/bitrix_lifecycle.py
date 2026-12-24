import json
import hmac
import re
from urllib.parse import parse_qsl
from uuid import uuid4
from fastapi import APIRouter,Request,HTTPException
from starlette.concurrency import run_in_threadpool
from backend.auth import _authorized_transaction
from backend.audit import _append
from backend.connectors.bitrix import BitrixError

router=APIRouter()

def parse_uninstall(body):
    if re.search(rb"%(?![0-9a-fA-F]{2})",body):
        raise BitrixError("invalid event")
    pairs=parse_qsl(body.decode(),strict_parsing=True,keep_blank_values=True,max_num_fields=50,errors="strict")
    fields=dict(pairs)
    allowed={"event","event_handler_id","ts","data[LANGUAGE_ID]","data[CLEAN]"}|{"auth["+k+"]" for k in ("domain","member_id","application_token","client_endpoint","server_endpoint","scope","status","user_id")}
    if len(fields)!=len(pairs) or fields.keys()-allowed or fields.get("event")!="ONAPPUNINSTALL":
        raise BitrixError("invalid event")
    return {k[5:-1]:v for k,v in fields.items() if k.startswith("auth[")}

def _disable(conn,user,tenant,installation):
    sub=conn.execute("SELECT handler_url,uninstall_handler_url FROM bitrix_subscription WHERE tenant_id=%s AND installation_id=%s FOR UPDATE",(tenant,installation)).fetchone()
    lines=conn.execute("SELECT connector_id,line_id FROM bitrix_line WHERE tenant_id=%s AND installation_id=%s FOR UPDATE",(tenant,installation)).fetchall()
    tasks=[("unbind",sub[0],0)] if sub else []
    if sub and sub[1]:tasks.append(("unbind",sub[1],0))
    for connector,line in lines:
        tasks.extend([("deactivate",connector,line),("unregister",connector,0)])
    for kind,target,line in tasks:
        conn.execute("""INSERT INTO bitrix_cleanup(tenant_id,installation_id,id,kind,target,line_id)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(tenant,installation,uuid4(),kind,target,line))
    if sub and sub[1]:
        conn.execute("UPDATE bitrix_cleanup SET event_name='ONAPPUNINSTALL' WHERE tenant_id=%s AND installation_id=%s AND kind='unbind' AND target=%s",(tenant,installation,sub[1]))
    conn.execute("UPDATE bitrix_subscription SET uninstall_active=false,uninstall_reservation=NULL,active=false,reservation=NULL WHERE tenant_id=%s AND installation_id=%s",(tenant,installation))
    conn.execute("UPDATE bitrix_line SET active=false,enabled=false,provisioning_reservation=NULL WHERE tenant_id=%s AND installation_id=%s",(tenant,installation))
    jobs=conn.execute("""SELECT o.message_id,o.status,o.lease_token FROM outbox o JOIN bitrix_reply r ON r.tenant_id=o.tenant_id AND r.message_id=o.message_id
        WHERE r.tenant_id=%s AND r.installation_id=%s AND o.status IN ('pending','processing') FOR UPDATE OF o""",(tenant,installation)).fetchall()
    for mid,status,lease in jobs:
        outcome="uncertain" if status=="processing" else "failed"
        if lease:
            conn.execute("UPDATE delivery_attempt SET status='uncertain',finished_at=clock_timestamp() WHERE tenant_id=%s AND message_id=%s AND lease_token=%s",(tenant,mid,lease))
        conn.execute("UPDATE outbox SET status=%s,lease_token=NULL,lease_expires_at=NULL,last_error='installation disabled' WHERE tenant_id=%s AND message_id=%s",(outcome,tenant,mid))
        _append(conn,user,tenant,"queue.process",mid,result="failed")
    crm_jobs=conn.execute("""UPDATE crm_operation o SET status=CASE WHEN o.status='processing' THEN 'uncertain' ELSE 'failed' END,
        lease_token=NULL,lease_expires_at=NULL FROM crm_binding b WHERE o.tenant_id=%s AND b.tenant_id=o.tenant_id
        AND b.id=o.binding_id AND b.installation_id=%s AND o.status IN ('pending','processing') RETURNING o.id""",(tenant,installation)).fetchall()
    for (oid,) in crm_jobs:_append(conn,user,tenant,"crm.sync",oid,result="failed")
    conn.execute("UPDATE bitrix_installation SET status='uninstalled',uninstalled_at=clock_timestamp(),refresh_reservation=NULL WHERE tenant_id=%s AND id=%s",(tenant,installation))
    _append(conn,user,tenant,"account.manage",installation)

def uninstall(pool,service,tenant,installation,ring,client,auth):
    with _authorized_transaction(pool,service,tenant,"queue.receive") as conn:
        row=conn.execute("SELECT domain,member_id,client_id,status,key_version,nonce,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s FOR UPDATE",(tenant,installation)).fetchone()
        if not row or row[:3]!=(client.domain,client.member_id,client.client_id):
            raise BitrixError("event rejected")
        secret=json.loads(ring.decrypt(tenant,installation,"bitrix24",*row[4:]))["application_token"]
        if auth.get("domain")!=row[0] or auth.get("member_id")!=row[1] or auth.get("client_endpoint")!="https://"+row[0]+"/rest/" or auth.get("server_endpoint") not in {"https://oauth.bitrix.info/rest/","https://oauth.bitrix24.tech/rest/"} or not hmac.compare_digest(secret.encode(),auth.get("application_token","").encode()):
            raise BitrixError("event rejected")
        if row[3]=="uninstalled":
            return False
        _disable(conn,service,tenant,installation)
        return True

def authorized_disable(pool,user,tenant,installation):
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        row=conn.execute("SELECT status FROM bitrix_installation WHERE tenant_id=%s AND id=%s FOR UPDATE",(tenant,installation)).fetchone()
        if not row:
            raise BitrixError("installation unavailable")
        if row[0]=="uninstalled":
            return False
        _disable(conn,user,tenant,installation)
        return True

@router.post("/bitrix/uninstall")
async def uninstall_endpoint(request:Request):
    config=getattr(request.app.state,"bitrix_uninstall_config",None)
    if config is None:
        raise HTTPException(503,"handler unavailable")
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
        raise HTTPException(400,"invalid event")
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>65536:
            raise HTTPException(413,"body too large")
        body.extend(chunk)
    try:
        await run_in_threadpool(uninstall,*config,parse_uninstall(bytes(body)))
    except Exception:
        raise HTTPException(403,"event rejected") from None
    return {"status":"ok"}

def subscribe_uninstall(pool,user,service,tenant,installation,ring,client,handler):
    from urllib.parse import urlsplit
    from backend.connectors.bitrix_lines import _token
    url=urlsplit(handler)
    if url.scheme!="https" or not url.hostname or url.username or url.password or url.query or url.fragment or url.path!="/bitrix/uninstall":
        raise BitrixError("invalid handler")
    lease=uuid4()
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        if not conn.execute("SELECT 1 FROM bitrix_installation WHERE tenant_id=%s AND id=%s AND status='active' FOR SHARE",(tenant,installation)).fetchone():raise BitrixError("installation unavailable")
        if not conn.execute("UPDATE bitrix_subscription SET uninstall_handler_url=%s,uninstall_active=false,uninstall_reservation=%s WHERE tenant_id=%s AND installation_id=%s AND uninstall_reservation IS NULL AND (uninstall_handler_url IS NULL OR uninstall_handler_url=%s) RETURNING installation_id",(handler,lease,tenant,installation,handler)).fetchone():raise BitrixError("subscription unavailable")
    try:
        token,nonce=_token(pool,service,tenant,installation,ring,client)
        def present():
            rows=client.rest("event.get",token,{})
            if not isinstance(rows,list):raise BitrixError("invalid subscription list")
            return any(isinstance(x,dict) and x.get("event")=="ONAPPUNINSTALL" and x.get("handler")==handler and str(x.get("offline"))=="0" for x in rows)
        if not present():
            try:
                if client.rest("event.bind",token,{"event":"ONAPPUNINSTALL","handler":handler,"event_type":"online"}) is not True:raise BitrixError("bind failed")
            except BitrixError:
                if not present():raise
            if not present():raise BitrixError("bind unconfirmed")
        with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
            if not conn.execute("UPDATE bitrix_subscription s SET uninstall_active=true,uninstall_reservation=NULL FROM bitrix_installation i WHERE s.tenant_id=%s AND s.installation_id=%s AND s.uninstall_reservation=%s AND i.tenant_id=s.tenant_id AND i.id=s.installation_id AND i.status='active' AND i.nonce=%s AND i.refresh_reservation IS NULL RETURNING s.installation_id",(tenant,installation,lease,nonce)).fetchone():raise BitrixError("subscription changed")
            _append(conn,user,tenant,"account.manage",installation)
        return True
    finally:
        with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
            conn.execute("UPDATE bitrix_subscription SET uninstall_reservation=NULL WHERE tenant_id=%s AND installation_id=%s AND uninstall_reservation=%s",(tenant,installation,lease))
