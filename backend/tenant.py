"""Trusted server-side tenant scope; never accept unverified request tenant IDs."""
from contextlib import contextmanager
from uuid import UUID

@contextmanager
def tenant_transaction(pool, tenant_id: UUID):
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('gateway.tenant_id', %s, true)", (str(UUID(str(tenant_id))),))
            yield conn
