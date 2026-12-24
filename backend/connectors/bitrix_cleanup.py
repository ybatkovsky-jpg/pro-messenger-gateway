import json
from uuid import uuid4
from datetime import datetime,timezone
import httpx
from backend.auth import _authorized_transaction
from backend.audit import _append

def work_once(pool,user,tenant,installation,ring,client):
    lease=uuid4()
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        conn.execute("""UPDATE bitrix_cleanup SET status='uncertain',lease_token=NULL,lease_expires_at=NULL
            WHERE tenant_id=%s AND installation_id=%s AND status='processing' AND lease_expires_at<=clock_timestamp()""",(tenant,installation))
        row=conn.execute("""SELECT c.id,c.kind,c.target,c.line_id,i.domain,i.member_id,i.client_id,i.expires_at,i.key_version,i.nonce,i.ciphertext
            FROM bitrix_cleanup c JOIN bitrix_installation i ON i.tenant_id=c.tenant_id AND i.id=c.installation_id
            WHERE c.tenant_id=%s AND c.installation_id=%s AND c.status='pending' AND i.status='uninstalled'
            AND (c.kind!='unregister' OR NOT EXISTS(SELECT 1 FROM bitrix_cleanup d WHERE d.tenant_id=c.tenant_id AND d.installation_id=c.installation_id AND d.target=c.target AND d.kind='deactivate' AND d.status IN ('pending','processing')))
            ORDER BY CASE c.kind WHEN 'unbind' THEN 0 WHEN 'deactivate' THEN 1 ELSE 2 END,c.id LIMIT 1 FOR UPDATE OF c SKIP LOCKED""",(tenant,installation)).fetchone()
        if not row:return False
        mid,kind,target,line,domain,member,code,expiry,v,n,c=row
        conn.execute("UPDATE bitrix_cleanup SET status='processing',lease_token=%s,lease_expires_at=clock_timestamp()+interval '60 seconds' WHERE tenant_id=%s AND id=%s",(lease,tenant,mid))
        _append(conn,user,tenant,"queue.process",mid)
    outcome="unavailable"
    if (domain,member,code)==(client.domain,client.member_id,client.client_id) and expiry>datetime.now(timezone.utc):
        try:
            token=json.loads(ring.decrypt(tenant,installation,"bitrix24",v,n,c))["access_token"]
            method,params={"unbind":("event.unbind",{"event":"ONIMCONNECTORMESSAGEADD","handler":target,"event_type":"online"}),"deactivate":("imconnector.activate",{"CONNECTOR":target,"LINE":line,"ACTIVE":"0"}),"unregister":("imconnector.unregister",{"ID":target})}[kind]
            with httpx.Client(transport=client._transport,timeout=10,follow_redirects=False,trust_env=False) as http:
                response=http.post("https://"+domain+"/rest/"+method,json={**params,"auth":token})
            data=response.json()
            if response.status_code in (401,403) or data.get("error") in ("expired_token","invalid_token","NO_AUTH_FOUND","APPLICATION_NOT_FOUND"):
                outcome="unavailable"
            elif response.status_code==200 and not data.get("error") and _confirmed(kind,data.get("result")):
                outcome="accepted"
            elif 400<=response.status_code<500 and response.status_code not in (408,429):
                outcome="failed"
            else:outcome="uncertain"
        except Exception:outcome="uncertain"
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        changed=conn.execute("""UPDATE bitrix_cleanup SET status=%s,lease_token=NULL,lease_expires_at=NULL
            WHERE tenant_id=%s AND id=%s AND lease_token=%s AND status='processing' AND lease_expires_at>clock_timestamp() RETURNING id""",(outcome,tenant,mid,lease)).fetchone()
        if changed:_append(conn,user,tenant,"queue.process",mid,result="success" if outcome=="accepted" else "failed")
    return True


def _confirmed(kind,result):
    if kind=="unbind":return isinstance(result,dict) and type(result.get("count")) is int and result["count"]>0
    if kind=="unregister":return isinstance(result,dict) and result.get("result") is True
    return kind=="deactivate" and result is True
