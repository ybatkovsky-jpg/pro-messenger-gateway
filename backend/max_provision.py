"""Offline provisioning by a trusted migration/admin connection only."""
import hashlib
from uuid import UUID,uuid4
from backend.audit import _append

def provision(conn,tenant,owner,service,bot_id,token,secret,ring):
    tenant,owner,service=map(lambda x:UUID(str(x)),(tenant,owner,service))
    if type(bot_id)!=int or not 0<bot_id<2**63:raise ValueError("invalid bot")
    if not isinstance(token,bytes) or not 1<=len(token)<=4096 or any(not 33<=c<=126 for c in token):raise ValueError("invalid token")
    if not isinstance(secret,str) or not 32<=len(secret)<=256 or not secret.isascii():raise ValueError("invalid secret")
    account,opaque=uuid4(),uuid4()
    with conn.transaction():
        for actor,roles in ((owner,["owner","admin"]),(service,["service"])):
            if not conn.execute("""SELECT 1 FROM membership m JOIN app_user u ON u.id=m.user_id
                WHERE m.tenant_id=%s AND m.user_id=%s AND m.active AND u.active AND m.role=ANY(%s) FOR SHARE OF m,u""",(tenant,actor,roles)).fetchone():
                raise ValueError("invalid provisioning identity")
        v,n,c=ring.encrypt(tenant,account,"max",token)
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'max',%s)",(tenant,account,str(bot_id)))
        conn.execute("INSERT INTO encrypted_credential VALUES (%s,%s,'max',%s,%s,%s)",(tenant,account,v,n,c))
        conn.execute("INSERT INTO max_installation(opaque_id,tenant_id,account_id,service_user_id,secret_hash,bot_id) VALUES (%s,%s,%s,%s,%s,%s)",(opaque,tenant,account,service,hashlib.sha256(secret.encode()).digest(),bot_id))
        _append(conn,owner,tenant,"account.manage",account)
        _append(conn,owner,tenant,"credential.store",account)
    return account,opaque
