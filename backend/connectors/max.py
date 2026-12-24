"""MAX Bot API contract; explicit mock transport only until live approval."""
import httpx
from datetime import datetime,timezone
from backend.connectors.telegram import Result

BASE="https://platform-api2.max.ru"

def normalize(payload,bot_id):
    if not isinstance(payload,dict):
        raise ValueError("invalid update")
    if payload.get("update_type")!="message_created":
        return None
    m=payload.get("message")
    if not isinstance(m,dict):
        raise ValueError("invalid message")
    body=m.get("body")
    if not isinstance(body,dict) or not isinstance(body.get("text"),str):
        return None
    sender=m.get("sender")
    recipient=m.get("recipient")
    if not isinstance(sender,dict) or not isinstance(recipient,dict):
        raise ValueError("invalid message")
    if sender.get("is_bot") is True or sender.get("user_id")==bot_id:
        return None
    mid=body.get("mid")
    uid=sender.get("user_id")
    chat=recipient.get("chat_id")
    stamp=m.get("timestamp")
    if not valid_mid(mid) or any(type(x)!=int or not 0<x<2**63 for x in (uid,chat,stamp)):
        raise ValueError("invalid message")
    if not body["text"].strip() or len(body["text"])>4000 or "\x00" in body["text"]:
        raise ValueError("invalid text")
    try:
        sent=datetime.fromtimestamp(stamp/1000,timezone.utc)
    except (ValueError,OverflowError,OSError):
        raise ValueError("invalid timestamp") from None
    return "message_created:"+mid,mid,str(uid),str(chat),sent,body["text"]

def valid_mid(value):
    return isinstance(value,str) and 0<len(value)<=512 and value.isascii() and all(33<=ord(c)<=126 for c in value)

class MaxClient:
    def __init__(self,transport):
        if not isinstance(transport,httpx.MockTransport):
            raise ValueError("MAX live transport disabled")
        self.transport=transport

    def send_message(self,token,chat_id,text):
        try:
            if isinstance(token,bytes):token=token.decode("ascii")
            if not isinstance(token,str) or not token or len(token)>4096 or any(not 33<=ord(c)<=126 for c in token):
                return Result("failed")
            chat=int(chat_id)
            if not 0<chat<2**63 or not isinstance(text,str) or not 0<len(text)<=4000:
                return Result("failed")
            with httpx.Client(transport=self.transport,timeout=10,follow_redirects=False,trust_env=False) as client:
                response=client.post(BASE+"/messages",params={"chat_id":chat},headers={"Authorization":token},json={"text":text})
            if response.status_code in (400,401,403):
                return Result("failed")
            if response.status_code==429:
                # No documented rejection proof in this baseline: fail closed.
                return Result("uncertain")
            if response.status_code==200:
                mid=response.json()["message"]["body"]["mid"]
                if valid_mid(mid):
                    return Result("accepted",provider_message_id=mid)
            return Result("uncertain")
        except Exception:
            return Result("uncertain")
