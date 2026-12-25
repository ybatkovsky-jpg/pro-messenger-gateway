from uuid import UUID
from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append

def revoke_account(pool,user,tenant,account,request_key):
    tenant,account,key=map(lambda x:UUID(str(x)),(tenant,account,request_key))
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        row=conn.execute("SELECT active FROM channel_account WHERE tenant_id=%s AND id=%s FOR UPDATE",(tenant,account)).fetchone()
        if not row:raise AccessDenied("account unavailable")
        if not row[0]:return False
        conn.execute("UPDATE channel_account SET active=false,generation=generation+1 WHERE tenant_id=%s AND id=%s",(tenant,account))
        conn.execute("SELECT disable_telegram_installation(%s)",(account,))
        conn.execute("""UPDATE delivery_attempt a SET status='uncertain',finished_at=clock_timestamp()
          FROM outbox o JOIN message m ON m.tenant_id=o.tenant_id AND m.id=o.message_id
          WHERE a.tenant_id=o.tenant_id AND a.message_id=o.message_id AND a.lease_token=o.lease_token
          AND o.tenant_id=%s AND m.account_id=%s AND o.status='processing'""",(tenant,account))
        cancelled=conn.execute("""UPDATE outbox o SET status=CASE WHEN o.status='pending' THEN 'failed' ELSE 'uncertain' END,
          lease_token=NULL,lease_expires_at=NULL FROM message m
          WHERE m.tenant_id=o.tenant_id AND m.id=o.message_id AND o.tenant_id=%s AND m.account_id=%s
          AND o.status IN ('pending','processing') RETURNING o.message_id,o.status""",(tenant,account)).fetchall()
        for message_id,status in cancelled:
            _append(conn,user,tenant,"queue.process",message_id,result="failed",request_id=key)
        for table in ("bitrix_delivery","bitrix_receipt"):
            conn.execute("UPDATE "+table+" d SET status=CASE WHEN d.status='processing' THEN 'uncertain' ELSE 'failed' END,lease_token=NULL,lease_expires_at=NULL FROM message m WHERE m.tenant_id=d.tenant_id AND m.id=d.message_id AND d.tenant_id=%s AND m.account_id=%s AND d.status IN ('blocked','pending','processing')",(tenant,account))
        conn.execute("""UPDATE crm_operation o SET status=CASE WHEN o.status='processing' THEN 'uncertain' ELSE 'failed' END,lease_token=NULL,lease_expires_at=NULL
          FROM crm_binding b WHERE b.tenant_id=o.tenant_id AND b.id=o.binding_id AND o.tenant_id=%s AND b.account_id=%s AND o.status IN ('pending','processing')""",(tenant,account))
        conn.execute("UPDATE inbox_event SET status='failed' WHERE tenant_id=%s AND account_id=%s AND status='pending'",(tenant,account))
        _append(conn,user,tenant,"account.manage",account,request_id=key)
        return True
