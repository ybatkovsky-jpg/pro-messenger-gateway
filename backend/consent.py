from uuid import uuid4
from backend.auth import _authorized_transaction,AccessDenied
from backend.audit import _append

SCOPES=frozenset({"marketing","service_updates"})
SOURCES=frozenset({"explicit_opt_in","written","import_verified"})

class ConsentError(AccessDenied):
    pass

def _validate(subject,scope,source=None):
    if not isinstance(subject,str) or not subject.strip() or len(subject)>512 or not isinstance(scope,str) or scope not in SCOPES:
        raise ConsentError("invalid consent metadata")
    if source is not None and (not isinstance(source,str) or source not in SOURCES):
        raise ConsentError("invalid consent metadata")

def _active(conn,tenant,account,provider,subject,scope,lock=False):
    return conn.execute("SELECT id FROM consent WHERE tenant_id=%s AND account_id=%s AND provider=%s AND external_subject_id=%s AND scope=%s AND revoked_at IS NULL"+(" FOR SHARE" if lock else ""),(tenant,account,provider,subject,scope)).fetchone()

def grant(pool,user,tenant,account,provider,subject,scope,source):
    _validate(subject,scope,source)
    if source is None:
        raise ConsentError("invalid consent metadata")
    with _authorized_transaction(pool,user,tenant,"consent.manage",account) as conn:
        row=conn.execute("""INSERT INTO consent(tenant_id,id,account_id,provider,external_subject_id,scope,source)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (tenant_id,account_id,provider,external_subject_id,scope) WHERE revoked_at IS NULL DO NOTHING RETURNING id""",(tenant,uuid4(),account,provider,subject,scope,source)).fetchone()
        if not row:
            row=_active(conn,tenant,account,provider,subject,scope,True)
            if not row:
                raise ConsentError("consent changed; retry")
            return row[0]
        _append(conn,user,tenant,"consent.grant",row[0])
        return row[0]

def revoke(pool,user,tenant,account,provider,subject,scope):
    _validate(subject,scope)
    with _authorized_transaction(pool,user,tenant,"consent.manage",account) as conn:
        row=conn.execute("""UPDATE consent SET revoked_at=clock_timestamp()
            WHERE tenant_id=%s AND account_id=%s AND provider=%s AND external_subject_id=%s AND scope=%s AND revoked_at IS NULL RETURNING id""",(tenant,account,provider,subject,scope)).fetchone()
        if not row:
            return False
        _append(conn,user,tenant,"consent.revoke",row[0])
        return True

def check(pool,user,tenant,account,provider,subject,scope):
    _validate(subject,scope)
    with _authorized_transaction(pool,user,tenant,"consent.read",account) as conn:
        return bool(_active(conn,tenant,account,provider,subject,scope))

def _require_for_conversation(conn,tenant,account,conversation,scope):
    row=conn.execute("""SELECT a.provider,c.external_chat_id FROM conversation c
        JOIN channel_account a ON a.tenant_id=c.tenant_id AND a.id=c.account_id
        WHERE c.tenant_id=%s AND c.account_id=%s AND c.id=%s""",(tenant,account,conversation)).fetchone()
    if not row:
        raise ConsentError("active consent required")
    provider,subject=row
    _validate(subject,scope)
    if not _active(conn,tenant,account,provider,subject,scope,True):
        raise ConsentError("active consent required")
