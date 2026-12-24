"""Application boundary. Identity must come from a verified server-side principal."""
from contextlib import contextmanager
from uuid import UUID

PERMISSIONS = {
    "owner": frozenset({"tenant.read","conversation.read","message.read","message.send","account.manage","membership.manage"}),
    "admin": frozenset({"tenant.read","conversation.read","message.read","message.send","account.manage"}),
    "operator": frozenset({"conversation.read","message.read","message.send"}),
    "auditor": frozenset({"tenant.read","conversation.read","message.read"}),
    "service": frozenset({"queue.receive","queue.process"}),
}

class AccessDenied(PermissionError):
    pass

@contextmanager
def authorized_transaction(pool, verified_user_id, requested_tenant_id, action):
    """Only trusted authentication middleware may supply verified_user_id.
    Requested tenant is a selector, never proof of membership.
    Raw connection is for trusted repository code, not arbitrary client SQL.
    """
    user = UUID(str(verified_user_id))
    tenant = UUID(str(requested_tenant_id))
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('gateway.tenant_id','',true)")
            conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(user),))
            row = conn.execute("""SELECT m.role FROM membership m JOIN app_user u ON u.id=m.user_id
                WHERE m.user_id=%s AND m.tenant_id=%s AND m.active AND u.active""",(user,tenant)).fetchone()
            if not row or action not in PERMISSIONS.get(row[0],frozenset()):
                raise AccessDenied("access denied")
            conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
            yield conn
