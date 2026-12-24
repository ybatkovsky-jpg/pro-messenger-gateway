"""Tenant-scoped queue primitives; callers must authenticate tenant before use."""
import hashlib
import json
import random
from uuid import uuid4
from psycopg.types.json import Jsonb
from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append

MAX_ATTEMPTS = 5

class PayloadConflict(ValueError):
    pass

def receive(pool,user,tenant, account, provider, key, payload,*,telegram_webhook=False):
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    with _authorized_transaction(pool,user,tenant,"queue.receive") as conn:
        if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active FOR SHARE",(tenant,account)).fetchone():raise AccessDenied("account revoked")
        row = conn.execute("""INSERT INTO inbox_event(tenant_id,id,account_id,provider,event_key,payload,payload_hash,telegram_webhook)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (tenant_id,account_id,provider,event_key) DO NOTHING RETURNING id""",
          (tenant,uuid4(),account,provider,key,Jsonb(payload),digest,telegram_webhook)).fetchone()
        if row:
            _append(conn,user,tenant,"queue.receive",row[0])
            return row[0], True
        row = conn.execute("SELECT id,payload_hash FROM inbox_event WHERE tenant_id=%s AND account_id=%s AND provider=%s AND event_key=%s",(tenant,account,provider,key)).fetchone()
        if row[1] != digest:
            raise PayloadConflict(key)
        _append(conn,user,tenant,"queue.receive",row[0])
        return row[0], False

def materialize(pool,user,tenant, event, account, conversation, body, after_message=lambda: None):
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        row = conn.execute("SELECT status,account_id,telegram_webhook,max_webhook FROM inbox_event WHERE tenant_id=%s AND id=%s FOR UPDATE",(tenant,event)).fetchone()
        if not row or row[0] != "pending":
            return None
        if row[2] or row[3]:
            raise ValueError("use provider ingress materializer")
        if row[1] != account:
            raise ValueError("event account mismatch")
        if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND active FOR SHARE",(tenant,account)).fetchone():return None
        message = uuid4()
        conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body)
          VALUES (%s,%s,%s,%s,'inbound',%s,%s)""",(tenant,account,conversation,message,str(event),body))
        after_message()
        conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(tenant,message))
        conn.execute("UPDATE inbox_event SET status='materialized',attempts=attempts+1 WHERE tenant_id=%s AND id=%s",(tenant,event))
        _append(conn,user,tenant,"queue.process",message)
        return message

def claim(pool,user,tenant, lease_seconds=60,*,telegram_only=False,max_only=False):
    if telegram_only and max_only:raise ValueError('conflicting provider filters')
    if lease_seconds <= 0:
        raise ValueError("positive lease required")
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        # Expired external calls may have succeeded. Quarantine rather than blindly resend.
        expired = conn.execute("""SELECT message_id,lease_token FROM outbox WHERE tenant_id=%s
          AND status='processing' AND lease_expires_at<=clock_timestamp() FOR UPDATE SKIP LOCKED""",(tenant,)).fetchall()
        for message,token in expired:
            conn.execute("UPDATE delivery_attempt SET status='expired',finished_at=clock_timestamp() WHERE tenant_id=%s AND message_id=%s AND lease_token=%s",(tenant,message,token))
            conn.execute("UPDATE outbox SET status='uncertain',lease_token=NULL,lease_expires_at=NULL,last_error='lease expired' WHERE tenant_id=%s AND message_id=%s",(tenant,message))
            _append(conn,user,tenant,"queue.process",message)
        row = conn.execute("""SELECT message_id,attempts FROM outbox WHERE tenant_id=%s AND status='pending'
          AND EXISTS (SELECT 1 FROM message m JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id WHERE m.tenant_id=outbox.tenant_id AND m.id=outbox.message_id AND a.active) AND next_attempt_at<=clock_timestamp() AND attempts<%s AND EXISTS (SELECT 1 FROM message m JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id WHERE m.tenant_id=outbox.tenant_id AND m.id=outbox.message_id AND ((%s AND a.provider='max' AND m.direction='outbound') OR (NOT %s AND a.provider<>'max' AND (NOT %s OR (a.provider='telegram' AND m.direction='outbound'))))) ORDER BY next_attempt_at,message_id LIMIT 1 FOR UPDATE SKIP LOCKED""",(tenant,MAX_ATTEMPTS,max_only,max_only,telegram_only)).fetchone()
        if not row:
            return None
        message,attempts=row
        if max_only:
            route=conn.execute("""SELECT m.account_id,c.external_chat_id FROM message m JOIN conversation c
              ON c.tenant_id=m.tenant_id AND c.account_id=m.account_id AND c.id=m.conversation_id
              WHERE m.tenant_id=%s AND m.id=%s""",(tenant,message)).fetchone()
            account,chat=route
            # Nonblocking account-scoped serialization avoids waiting with an outbox lock.
            if not conn.execute("SELECT pg_try_advisory_xact_lock(718202607,hashtext(%s))",(str(tenant)+":"+str(account),)).fetchone()[0]:return None
            conn.execute("DELETE FROM max_rate_reservation WHERE tenant_id=%s AND account_id=%s AND reserved_at<=clock_timestamp()-interval '1 second'",(tenant,account))
            total,dialog=conn.execute("SELECT count(*),count(*) FILTER (WHERE chat_id=%s) FROM max_rate_reservation WHERE tenant_id=%s AND account_id=%s",(chat,tenant,account)).fetchone()
            if total>=30 or dialog>=2:return None
            conn.execute("INSERT INTO max_rate_reservation(tenant_id,account_id,id,chat_id) VALUES (%s,%s,%s,%s)",(tenant,account,uuid4(),chat))
        token=uuid4()
        conn.execute("""UPDATE outbox SET status='processing',attempts=attempts+1,lease_token=%s,
          lease_expires_at=clock_timestamp()+%s*interval '1 second' WHERE tenant_id=%s AND message_id=%s""",(token,lease_seconds,tenant,message))
        conn.execute("INSERT INTO delivery_attempt(tenant_id,message_id,lease_token,attempt,status) VALUES (%s,%s,%s,%s,'processing')",(tenant,message,token,attempts+1))
        _append(conn,user,tenant,"queue.process",message)
        return message,token,attempts+1

def finish(pool,user,tenant,job,outcome,retry_after=0,*,provider_message_id=None):
    message,token,attempt=job
    if outcome not in ("accepted","retry","failed","uncertain"):
        raise ValueError("unknown outcome")
    if provider_message_id is not None and outcome!='accepted':
        raise ValueError('invalid provider acceptance')
    status=outcome
    delay=0
    if outcome=="retry":
        status="failed" if attempt>=MAX_ATTEMPTS else "pending"
        delay=max(retry_after,min(300,2**attempt+random.random()))
    with _authorized_transaction(pool,user,tenant,"queue.process") as conn:
        row=conn.execute("""UPDATE outbox SET status=%s,lease_token=NULL,lease_expires_at=NULL,
          next_attempt_at=clock_timestamp()+%s*interval '1 second',last_error=%s,provider_message_id=%s,accepted_at=CASE WHEN %s='accepted' THEN clock_timestamp() ELSE NULL END
          WHERE tenant_id=%s AND message_id=%s AND lease_token=%s AND status='processing'
          AND lease_expires_at>clock_timestamp() RETURNING message_id""",
          (status,delay,None if outcome=="accepted" else outcome,provider_message_id,status,tenant,message,token)).fetchone()
        if not row:
            return False
        conn.execute("UPDATE delivery_attempt SET status=%s,finished_at=clock_timestamp() WHERE tenant_id=%s AND message_id=%s AND lease_token=%s",
          ("failed" if status=="failed" else outcome,tenant,message,token))
        if status=="accepted" and provider_message_id:
            conn.execute("""INSERT INTO bitrix_receipt(tenant_id,message_id) SELECT tenant_id,message_id FROM bitrix_reply WHERE tenant_id=%s AND message_id=%s AND binding_id IS NOT NULL ON CONFLICT DO NOTHING""",(tenant,message))
        _append(conn,user,tenant,"queue.process",message)
        return True

def work_once(pool,user,tenant,sender):
    job=claim(pool,user,tenant)
    if not job:
        return False
    # claim transaction and pool checkout ended before external call.
    try:
        outcome,retry_after=sender(job[0])
    except Exception:
        outcome,retry_after="uncertain",0
    return finish(pool,user,tenant,job,outcome,retry_after)
