import logging
import re
from dataclasses import dataclass
import httpx
from backend.auth import _authorized_transaction
from backend.credentials import load,CredentialError
from backend.consent import _require_for_conversation,ConsentError
from backend.queue import claim,finish

# HTTPX INFO and httpcore DEBUG can contain token-bearing URL paths.
# Suppress these library loggers before any connector request.
for name in ("httpx","httpcore"):
    logging.getLogger(name).setLevel(logging.CRITICAL+1)

@dataclass(frozen=True)
class Result:
    outcome: str
    retry_after: int=0
    provider_message_id: str|None=None

class TelegramClient:
    def __init__(self,transport):
        # Explicit transport required; mock-first, no implicit live network.
        self._transport=transport

    def send_message(self,token,chat_id,text):
        try:
            if isinstance(token,bytes):
                token=token.decode("ascii")
            if not isinstance(token,str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",token):
                return Result("failed")
            with httpx.Client(transport=self._transport,timeout=10,follow_redirects=False,trust_env=False) as client:
                response=client.post("https://api.telegram.org/bot"+token+"/sendMessage",json={"chat_id":chat_id,"text":text})
            status=response.status_code
            if status==429:
                try:
                    delay=response.json().get("parameters",{}).get("retry_after",0)
                    if type(delay)!=int or not 0<=delay<=86400:
                        return Result("uncertain")
                except Exception:
                    return Result("uncertain")
                return Result("retry",delay)
            if 500<=status<=599:
                return Result("retry")
            if status in (400,401,403,404):
                return Result("failed")
            if status==200:
                data=response.json()
                if data.get("ok") is True:
                    mid=data.get("result",{}).get("message_id")
                    if type(mid)==int and mid>0:
                        return Result("accepted",provider_message_id=str(mid))
            return Result("uncertain")
        except Exception:
            # Never propagate HTTP exception/request/response or token-bearing URL.
            return Result("uncertain")

def work_telegram_once(pool,user,tenant,keyring,client):
    job=claim(pool,user,tenant,telegram_only=True)
    if not job:
        return False
    mid,lease,_=job
    try:
        with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
            row=conn.execute("""SELECT m.account_id,m.conversation_id,m.body,m.proactive_scope,c.external_chat_id
                FROM outbox o JOIN message m ON m.tenant_id=o.tenant_id AND m.id=o.message_id
                JOIN conversation c ON c.tenant_id=m.tenant_id AND c.account_id=m.account_id AND c.id=m.conversation_id
                JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id
                WHERE o.tenant_id=%s AND o.message_id=%s AND o.lease_token=%s AND o.status='processing'
                AND o.lease_expires_at>clock_timestamp() AND m.direction='outbound' AND a.provider='telegram' AND a.active""",(tenant,mid,lease)).fetchone()
        if not row:
            return False
        account,conversation,body,scope,chat=row
        token=load(pool,user,tenant,account,"telegram",keyring)
        with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
            if not conn.execute("SELECT 1 FROM outbox WHERE tenant_id=%s AND message_id=%s AND lease_token=%s AND status='processing' AND lease_expires_at>clock_timestamp()",(tenant,mid,lease)).fetchone():
                return False
            if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active FOR SHARE",(tenant,account)).fetchone():return False
            if scope is not None:
                _require_for_conversation(conn,tenant,account,conversation,scope)
        result=client.send_message(token,chat,body)
    except (ConsentError,CredentialError):
        result=Result("failed")
    except Exception:
        result=Result("uncertain")
    return finish(pool,user,tenant,job,result.outcome,result.retry_after,provider_message_id=result.provider_message_id)
