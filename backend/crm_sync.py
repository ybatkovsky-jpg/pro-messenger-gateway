"""Explicit mock-first worker. No scheduler or automatic create retry."""
from uuid import uuid4
from backend.auth import _authorized_transaction
from backend.audit import _append
from backend.connectors.crm import CRMError

class LostLease(Exception):pass

def claim(pool,user,tenant,installation):
    with _authorized_transaction(pool,user,tenant,"crm.sync") as conn:
        if not conn.execute("SELECT 1 FROM bitrix_installation WHERE tenant_id=%s AND id=%s AND status='active' FOR SHARE",(tenant,installation)).fetchone():return None
        expired=conn.execute("""UPDATE crm_operation o SET status='uncertain',lease_token=NULL,lease_expires_at=NULL
          FROM crm_binding b WHERE o.tenant_id=%s AND b.tenant_id=o.tenant_id AND b.id=o.binding_id AND b.installation_id=%s
          AND o.status='processing' AND o.lease_expires_at<=clock_timestamp() RETURNING o.id""",(tenant,installation)).fetchall()
        for (oid,) in expired:_append(conn,user,tenant,"crm.sync",oid,result="failed")
        row=conn.execute("""SELECT o.id FROM crm_operation o JOIN crm_binding b ON b.tenant_id=o.tenant_id AND b.id=o.binding_id
          JOIN channel_account a ON a.tenant_id=b.tenant_id AND a.id=b.account_id AND a.active
          JOIN bitrix_installation i ON i.tenant_id=b.tenant_id AND i.id=b.installation_id
          WHERE o.tenant_id=%s AND b.installation_id=%s AND i.status='active' AND o.status='pending' AND o.attempts<5 AND o.next_attempt_at<=clock_timestamp()
          ORDER BY o.created_at,o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED""",(tenant,installation)).fetchone()
        if not row:return None
        token=uuid4()
        conn.execute("""UPDATE crm_operation SET status='processing',attempts=attempts+1,lease_token=%s,lease_expires_at=clock_timestamp()+interval '60 seconds'
          WHERE tenant_id=%s AND id=%s""",(token,tenant,row[0]))
        _append(conn,user,tenant,"crm.sync",row[0])
        return row[0],token

def _locked(conn,tenant,installation,job,client):
    oid,token=job
    if not conn.execute("SELECT 1 FROM bitrix_installation WHERE tenant_id=%s AND id=%s AND status='active' AND domain=%s FOR SHARE",(tenant,installation,client._domain)).fetchone():raise LostLease()
    row=conn.execute("""SELECT o.binding_id,b.identity_id,b.entity_type,o.contact_fields,o.entity_fields,
       c.origin_key,c.crm_contact_id,c.create_intent,b.origin_key,b.crm_entity_id,b.create_intent,o.attempts
       FROM crm_operation o JOIN crm_binding b ON b.tenant_id=o.tenant_id AND b.id=o.binding_id
       JOIN crm_identity c ON c.tenant_id=b.tenant_id AND c.id=b.identity_id
       JOIN channel_account a ON a.tenant_id=b.tenant_id AND a.id=b.account_id AND a.active
          JOIN bitrix_installation i ON i.tenant_id=b.tenant_id AND i.id=b.installation_id
       WHERE o.tenant_id=%s AND o.id=%s AND o.lease_token=%s AND o.status='processing'
       AND o.lease_expires_at>clock_timestamp() AND i.id=%s AND i.status='active' AND i.domain=%s
       FOR SHARE OF a,i FOR UPDATE OF o,b,c""",(tenant,oid,token,installation,client._domain)).fetchone()
    if not row:raise LostLease()
    return row

def _finish(pool,user,tenant,installation,job,client,status,delay=0):
    with _authorized_transaction(pool,user,tenant,"crm.sync") as conn:
        row=_locked(conn,tenant,installation,job,client)
        if status=="pending" and row[11]>=5:status="failed"
        conn.execute("""UPDATE crm_operation SET status=%s,lease_token=NULL,lease_expires_at=NULL,
           next_attempt_at=clock_timestamp()+%s*interval '1 second' WHERE tenant_id=%s AND id=%s""",(status,delay,tenant,job[0]))
        _append(conn,user,tenant,"crm.sync",job[0],result="success" if status=="accepted" else "failed")

def _resolve(pool,user,tenant,installation,job,client,contact,visibility_verified):
    with _authorized_transaction(pool,user,tenant,"crm.sync") as conn:
        row=_locked(conn,tenant,installation,job,client)
        entity="contact" if contact else row[2]
        key,stored,intent=row[5:8] if contact else row[8:11]
        fields=dict(row[3] if contact else row[4])
        if not contact:fields["contactsId"]=[row[6]]
    matches=client.find(entity,key)
    if len(matches)>1:raise CRMError("conflict")
    if stored is not None and matches!=[stored]:raise CRMError("conflict")
    if matches:
        remote=matches[0]
    else:
        if intent or not visibility_verified:raise CRMError("uncertain")
        if not (set(fields)&({"name","lastName"} if contact else {"title"})):raise CRMError("failed")
        with _authorized_transaction(pool,user,tenant,"crm.sync") as conn:
            current=_locked(conn,tenant,installation,job,client)
            if current[7 if contact else 10] or current[6 if contact else 9] is not None:raise CRMError("retry")
            table="crm_identity" if contact else "crm_binding"
            conn.execute("UPDATE "+table+" SET create_intent=true WHERE tenant_id=%s AND id=%s",(tenant,current[1 if contact else 0]))
            _append(conn,user,tenant,"crm.sync",job[0])
        remote=client.create(entity,key,fields)
    with _authorized_transaction(pool,user,tenant,"crm.sync") as conn:
        current=_locked(conn,tenant,installation,job,client)
        existing=current[6 if contact else 9]
        if existing is not None and existing!=remote:raise CRMError("conflict")
        table,column=("crm_identity","crm_contact_id") if contact else ("crm_binding","crm_entity_id")
        conn.execute("UPDATE "+table+" SET "+column+"=%s WHERE tenant_id=%s AND id=%s",(remote,tenant,current[1 if contact else 0]))
        _append(conn,user,tenant,"crm.sync",job[0])
        if not contact:
            conn.execute("UPDATE crm_operation SET status='accepted',lease_token=NULL,lease_expires_at=NULL WHERE tenant_id=%s AND id=%s",(tenant,job[0]))
            _append(conn,user,tenant,"crm.sync",job[0])

def work_once(pool,user,tenant,installation,client,*,visibility_verified=False):
    """Client and visibility attestation must be supplied by trusted server code."""
    job=claim(pool,user,tenant,installation)
    if not job:return False
    try:
        _resolve(pool,user,tenant,installation,job,client,True,visibility_verified is True)
        _resolve(pool,user,tenant,installation,job,client,False,visibility_verified is True)
    except LostLease:
        pass
    except CRMError as exc:
        status={"retry":"pending","denied":"failed","failed":"failed","uncertain":"uncertain","conflict":"conflict"}[exc.outcome]
        try:_finish(pool,user,tenant,installation,job,client,status,max(2,exc.retry_after))
        except LostLease:pass
    except Exception:
        try:_finish(pool,user,tenant,installation,job,client,"uncertain")
        except LostLease:pass
    return True
