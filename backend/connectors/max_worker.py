import time
import psycopg
from contextlib import contextmanager

from backend.auth import _authorized_transaction
from backend.credentials import load,CredentialError
from backend.consent import _require_for_conversation,ConsentError
from backend.queue import claim,finish
from backend.connectors.max import MaxClient,valid_mid
from backend.connectors.telegram import Result

@contextmanager
def dispatch_boundary(pool,tenant,account):
    # Session lock scoped to one bot account; no transaction or tenant-wide lock during HTTP.
    # A cooldown before every dispatch also covers a previous worker crash.
    with psycopg.connect(pool.conninfo) as conn:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_lock(718202610,hashtext(%s))",(str(tenant)+":"+str(account),))
        try:
            time.sleep(0.51)
            yield
        finally:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_unlock(718202610,hashtext(%s))",(str(tenant)+":"+str(account),))

def work_max_once(pool,user,tenant,keyring,client):
    if type(client) is not MaxClient:raise ValueError("mock MAX client required")
    job=claim(pool,user,tenant,max_only=True)
    if not job:return False
    mid,lease,_=job
    try:
        with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
            row=conn.execute("""SELECT m.account_id,m.conversation_id,m.body,m.proactive_scope,c.external_chat_id,a.generation
                FROM outbox o JOIN message m ON m.tenant_id=o.tenant_id AND m.id=o.message_id
                JOIN conversation c ON c.tenant_id=m.tenant_id AND c.account_id=m.account_id AND c.id=m.conversation_id
                JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id
                WHERE o.tenant_id=%s AND o.message_id=%s AND o.lease_token=%s AND o.status='processing'
                AND o.lease_expires_at>clock_timestamp() AND m.direction='outbound' AND a.provider='max' AND a.active""",(tenant,mid,lease)).fetchone()
        if not row:return False
        account,conversation,body,scope,chat,generation=row
        token=load(pool,user,tenant,account,"max",keyring)
        with dispatch_boundary(pool,tenant,account):
            with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
                if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND provider='max' AND active AND generation=%s FOR SHARE",(tenant,account,generation)).fetchone():return False
                if not conn.execute("SELECT 1 FROM outbox WHERE tenant_id=%s AND message_id=%s AND lease_token=%s AND status='processing' AND lease_expires_at>clock_timestamp()",(tenant,mid,lease)).fetchone():return False
                if scope is not None:_require_for_conversation(conn,tenant,account,conversation,scope)
            result=client.send_message(token,chat,body)
        if result.outcome=="accepted" and not valid_mid(result.provider_message_id):result=Result("uncertain")
    except (ConsentError,CredentialError):
        result=Result("failed")
    except Exception:
        result=Result("uncertain")
    # Terminal account revocation clears the lease atomically; stale finish cannot accept.
    return finish(pool,user,tenant,job,result.outcome,result.retry_after,provider_message_id=result.provider_message_id)
