import json
import logging
import re
from datetime import datetime,timedelta,timezone
from urllib.parse import parse_qs
from uuid import uuid4
import httpx
from fastapi import APIRouter,Request,HTTPException
from starlette.concurrency import run_in_threadpool
from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append
from backend.credentials import CredentialError

router=APIRouter()
for name in ("httpx","httpcore"):
    logging.getLogger(name).setLevel(logging.CRITICAL+1)

class BitrixError(ValueError):
    pass

class BitrixClient:
    def __init__(self,domain,client_id,client_secret,transport):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.bitrix24\.(?:ru|com|de|eu|kz|by|ua)",domain):
            raise BitrixError("unsupported portal")
        self.domain=domain
        self.client_id=client_id
        self._secret=client_secret
        self._transport=transport

    def _post(self,url,data):
        try:
            with httpx.Client(transport=self._transport,timeout=10,follow_redirects=False,trust_env=False) as client:
                response=client.post(url,data=data)
                result=response.json()
            if response.status_code!=200 or not isinstance(result,dict) or result.get("error"):
                raise BitrixError("Bitrix authorization failed")
            return result
        except Exception:
            raise BitrixError("Bitrix authorization failed") from None

    def verify(self,token):
        result=self._post("https://"+self.domain+"/rest/app.info",{"auth":token})
        if not isinstance(result.get("result"),dict) or result["result"].get("CODE")!=self.client_id:
            raise BitrixError("application verification failed")

    def exchange(self,code):
        return self._token("authorization_code","code",code)

    def refresh(self,token):
        return self._token("refresh_token","refresh_token",token)

    def _token(self,grant,field,value):
        return self._post("https://oauth.bitrix.info/oauth/token/",{"grant_type":grant,"client_id":self.client_id,"client_secret":self._secret,field:value})

def _tokens(data):
    try:
        access,refresh=data["access_token"],data["refresh_token"]
        expires=int(data["expires_in"])
        if not all(isinstance(v,str) and 0<len(v)<=8192 for v in (access,refresh)) or not 1<=expires<=86400:
            raise ValueError()
        return access,refresh,datetime.now(timezone.utc)+timedelta(seconds=expires)
    except (KeyError,ValueError,TypeError,OverflowError):
        raise BitrixError("invalid authorization data") from None

def _encrypt(ring,tenant,i,access,refresh,application):
    return ring.encrypt(tenant,i,"bitrix24",json.dumps({"access_token":access,"refresh_token":refresh,"application_token":application}).encode())

def install(pool,user,tenant,ring,client,auth):
    access,refresh,expiry=_tokens(auth)
    member=auth.get("member_id")
    application=auth.get("application_token")
    if not isinstance(member,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",member) or not isinstance(application,str) or not 0<len(application)<=8192:
        raise BitrixError("invalid installation")
    if auth.get("domain")!=client.domain or auth.get("client_endpoint")!="https://"+client.domain+"/rest/" or auth.get("server_endpoint")!="https://oauth.bitrix.info/rest/":
        raise BitrixError("portal mismatch")
    with _authorized_transaction(pool,user,tenant,"credential.manage") as conn:
        client.verify(access)
        # Bind only to trusted configured tenant; global uniqueness rejects foreign portal reuse.
        row=conn.execute("SELECT id,member_id,client_id FROM bitrix_installation WHERE tenant_id=%s AND domain=%s FOR UPDATE",(tenant,client.domain)).fetchone()
        if row and (row[1]!=member or row[2]!=client.client_id):
            raise BitrixError("installation identity mismatch")
        i=row[0] if row else uuid4()
        v,n,c=_encrypt(ring,tenant,i,access,refresh,application)
        conn.execute("""INSERT INTO bitrix_installation(tenant_id,id,domain,member_id,status,client_id,expires_at,key_version,nonce,ciphertext)
            VALUES (%s,%s,%s,%s,'active',%s,%s,%s,%s,%s)
            ON CONFLICT (tenant_id,id) DO UPDATE SET status='active',expires_at=EXCLUDED.expires_at,key_version=EXCLUDED.key_version,nonce=EXCLUDED.nonce,ciphertext=EXCLUDED.ciphertext""",(tenant,i,client.domain,member,client.client_id,expiry,v,n,c))
        _append(conn,user,tenant,"credential.store",i)
        return i

def refresh_if_needed(pool,user,tenant,i,ring,client):
    with _authorized_transaction(pool,user,tenant,"credential.read") as conn:
        row=conn.execute("SELECT domain,member_id,client_id,status,expires_at,key_version,nonce,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s FOR UPDATE",(tenant,i)).fetchone()
        if not row or row[0]!=client.domain or row[2]!=client.client_id or row[3]!='active':
            raise BitrixError("installation unavailable")
        if row[4]>datetime.now(timezone.utc)+timedelta(seconds=60):
            return False
        old=json.loads(ring.decrypt(tenant,i,"bitrix24",*row[5:]))
        result=client.refresh(old["refresh_token"])
        access,refresh,expiry=_tokens(result)
        if result.get("member_id")!=row[1] or result.get("client_endpoint")!="https://"+client.domain+"/rest/":
            raise BitrixError("portal mismatch")
        v,n,c=_encrypt(ring,tenant,i,access,refresh,old["application_token"])
        conn.execute("UPDATE bitrix_installation SET expires_at=%s,key_version=%s,nonce=%s,ciphertext=%s WHERE tenant_id=%s AND id=%s",(expiry,v,n,c,tenant,i))
        _append(conn,user,tenant,"credential.rotate",i)
        return True

@router.post("/bitrix/install")
async def install_endpoint(request:Request):
    config=getattr(request.app.state,"bitrix_config",None)
    if config is None:
        raise HTTPException(503,"installation unavailable")
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
        raise HTTPException(400,"invalid installation")
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>65536:
            raise HTTPException(413,"body too large")
        body.extend(chunk)
    try:
        fields=parse_qs(body.decode(),strict_parsing=True,max_num_fields=100)
        if any(len(v)!=1 for v in fields.values()) or fields.get("event")!=["ONAPPINSTALL"]:
            raise BitrixError("invalid installation")
        auth={k[5:-1]:v[0] for k,v in fields.items() if k.startswith("auth[") and k.endswith("]")}
        await run_in_threadpool(install,*config,auth)
    except Exception:
        raise HTTPException(403,"installation rejected") from None
    return {"status":"ok"}
