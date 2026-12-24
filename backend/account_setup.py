"""Trusted server-side setup; get_me must be an injected offline verifier."""
import hashlib
import hmac
import re
import secrets
from uuid import UUID,uuid4
from backend.auth import _authorized_transaction
from backend.audit import _append

class SetupConflict(ValueError): pass
class SetupError(ValueError): pass

def setup_telegram(pool,user,tenant,service,ring,get_me,token,request_key,pepper):
    tenant,service,key=map(lambda x:UUID(str(x)),(tenant,service,request_key))
    if not isinstance(token,str) or not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{20,128}",token):
        raise SetupError("invalid token")
    fingerprint=hmac.digest(pepper,tenant.bytes+service.bytes+token.encode(),"sha256")
    def existing(conn):
        row=conn.execute("SELECT account_id,fingerprint FROM telegram_setup_request WHERE tenant_id=%s AND request_key=%s",(tenant,key)).fetchone()
        if row and not hmac.compare_digest(bytes(row[1]),fingerprint):
            raise SetupConflict("request conflict")
        return row[0] if row else None
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        old=existing(conn)
        if old:return old,False
    try:
        bot=get_me(token)
        if not isinstance(bot,dict) or bot.get("is_bot") is not True or type(bot.get("id")) is not int or not 0<bot["id"]<2**63:
            raise ValueError()
        bot_id=bot["id"]
        if int(token.split(":")[0])!=bot_id:raise ValueError()
    except Exception:
        raise SetupError("bot verification failed") from None
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        conn.execute("SELECT pg_advisory_xact_lock(718202606,hashtext(%s))",(str(tenant),))
        old=existing(conn)
        if old:return old,False
        account,installation=uuid4(),uuid4()
        if conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND provider='telegram' AND external_id=%s",(tenant,str(bot_id))).fetchone():
            raise SetupConflict("account already exists")
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram',%s)",(tenant,account,str(bot_id)))
        version,nonce,cipher=ring.encrypt(tenant,account,"telegram",token.encode())
        conn.execute("INSERT INTO encrypted_credential VALUES (%s,%s,'telegram',%s,%s,%s)",(tenant,account,version,nonce,cipher))
        secret=secrets.token_urlsafe(32)
        conn.execute("SELECT register_telegram_installation(%s,%s,%s,%s,%s)",(installation,account,service,hashlib.sha256(secret.encode()).digest(),bot_id))
        conn.execute("INSERT INTO telegram_setup_request VALUES (%s,%s,%s,%s)",(tenant,key,account,fingerprint))
        _append(conn,user,tenant,"account.manage",account,request_id=key)
        _append(conn,user,tenant,"credential.store",account,request_id=key)
        return account,True
