"""Privileged privacy maintenance. Never imported by the web request path.

Tenant erasure runs in one transaction on a privileged (migration/admin)
connection. The runtime role has no privileges on the deletion ledger.
Retention reporting is a dry-run only: no automatic deletion is enabled.
"""
from uuid import UUID, uuid4

from psycopg import sql
from psycopg.types.json import Jsonb

RETENTION_DAYS = {"inbox_event": 30, "message": 180, "ai_draft": 180, "audit_event": 365}

# Append-only governance ledgers: identity/boolean metadata only, no message
# bodies or credentials. They are kept across tenant erasure by design.
PRESERVED_TABLES = frozenset({"ai_control_audit", "ai_control_cancellation", "privacy_deletion_ledger"})


class PrivacyError(RuntimeError):
    pass


def _uuid(value, name):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise PrivacyError("invalid " + name) from None


def _tenant_tables(conn):
    rows = conn.execute(
        "SELECT table_name FROM information_schema.columns "
        "WHERE table_schema='public' AND column_name='tenant_id' ORDER BY table_name"
    ).fetchall()
    tables = [row[0] for row in rows if row[0] not in PRESERVED_TABLES]
    if not conn.execute("SELECT to_regclass('public.tenant') IS NOT NULL").fetchone()[0]:
        raise PrivacyError("tenant table missing")
    if "tenant" not in tables:
        tables.append("tenant")
    return tables


def _delete_order(conn, tables):
    """Children before parents for every FK between tenant-owned tables."""
    fks = conn.execute(
        "SELECT c.conrelid::regclass::text, c.confrelid::regclass::text "
        "FROM pg_constraint c WHERE c.contype='f' AND c.connamespace='public'::regnamespace"
    ).fetchall()
    referenced = {table: set() for table in tables}
    for child, parent in fks:
        child = child.split(".")[-1].strip('"')
        parent = parent.split(".")[-1].strip('"')
        if child in referenced and parent in referenced and child != parent:
            referenced[parent].add(child)
    order = []
    remaining = set(tables)
    while remaining:
        ready = sorted(t for t in remaining if not (referenced[t] & remaining))
        if not ready:
            raise PrivacyError("cyclic FK dependency: " + ",".join(sorted(remaining)))
        for table in ready:
            remaining.remove(table)
            order.append(table)
    return order


def preserved_counts(conn, tenant):
    """Rows retained on purpose (identity-only append-only ledgers)."""
    tenant = _uuid(tenant, "tenant")
    result = {}
    for table in sorted(PRESERVED_TABLES):
        if not conn.execute("SELECT to_regclass(%s) IS NOT NULL", ("public." + table,)).fetchone()[0]:
            continue
        n = conn.execute(
            sql.SQL("SELECT count(*) FROM public.{} WHERE tenant_id=%s").format(sql.Identifier(table)), (tenant,)
        ).fetchone()[0]
        if n:
            result[table] = n
    return result


def _column_for(table):
    return "id" if table == "tenant" else "tenant_id"


def tenant_table_counts(conn, tenant):
    tenant = _uuid(tenant, "tenant")
    counts = {}
    for table in _delete_order(conn, _tenant_tables(conn)):
        n = conn.execute(
            sql.SQL("SELECT count(*) FROM public.{} WHERE {}=%s").format(
                sql.Identifier(table), sql.Identifier(_column_for(table))
            ),
            (tenant,),
        ).fetchone()[0]
        if n:
            counts[table] = n
    return counts


def delete_tenant(conn, tenant, request_key, reason, *, ledger_id=None, actor=None):
    """Erasable tenant data in FK order plus one append-only ledger row.

    The caller owns the transaction and must commit it. The runtime role must
    never be used here. Replaying the same request_key is idempotent.
    """
    tenant = _uuid(tenant, "tenant")
    request_key = _uuid(request_key, "request_key")
    if not isinstance(reason, str) or not 3 <= len(reason) <= 200:
        raise PrivacyError("reason must be 3..200 characters")
    existing = conn.execute(
        "SELECT id,tenant_id,counts,total_rows FROM privacy_deletion_ledger WHERE request_key=%s",
        (request_key,),
    ).fetchone()
    tables = _tenant_tables(conn)
    order = _delete_order(conn, tables)
    if existing:
        if existing[1] != tenant:
            raise PrivacyError("request_key belongs to another tenant")
        if tenant_table_counts(conn, tenant):
            raise PrivacyError("ledger exists but tenant rows remain")
        return {
            "ledger_id": existing[0], "tenant_id": tenant, "request_key": request_key,
            "counts": existing[2], "total_rows": existing[3], "already_recorded": True,
        }
    if not conn.execute("SELECT 1 FROM tenant WHERE id=%s", (tenant,)).fetchone():
        raise PrivacyError("tenant not found")
    counts = tenant_table_counts(conn, tenant)
    for table in order:
        conn.execute(
            sql.SQL("DELETE FROM public.{} WHERE {}=%s").format(
                sql.Identifier(table), sql.Identifier(_column_for(table))
            ),
            (tenant,),
        )
    remaining = tenant_table_counts(conn, tenant)
    if remaining:
        raise PrivacyError("tenant rows remain after delete: " + ",".join(sorted(remaining)))
    total = sum(counts.values())
    ledger = ledger_id if ledger_id is not None else uuid4()
    conn.execute(
        "INSERT INTO privacy_deletion_ledger(id,tenant_id,request_key,reason,counts,total_rows,executed_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (ledger, tenant, request_key, reason, Jsonb(counts), total, actor or conn.info.user),
    )
    return {
        "ledger_id": ledger, "tenant_id": tenant, "request_key": request_key,
        "counts": counts, "total_rows": total, "already_recorded": False,
        "preserved_rows": preserved_counts(conn, tenant),
    }


def export_ledger(conn):
    rows = conn.execute(
        "SELECT id::text,tenant_id::text,request_key::text,reason,counts,total_rows,executed_at,executed_by "
        "FROM privacy_deletion_ledger ORDER BY executed_at,id"
    ).fetchall()
    return [
        {
            "id": row[0], "tenant_id": row[1], "request_key": row[2], "reason": row[3],
            "counts": row[4], "total_rows": row[5],
            "executed_at": row[6].isoformat() if row[6] is not None else None,
            "executed_by": str(row[7]),
        }
        for row in rows
    ]


def reapply_ledger(conn, entries):
    """Re-run erasure for exported records after restoring an older backup."""
    results = []
    for entry in entries:
        results.append(delete_tenant(
            conn, entry["tenant_id"], entry["request_key"], entry["reason"],
            ledger_id=_uuid(entry["id"], "ledger id"),
        ))
    return results


def retention_preview(conn):
    """Dry-run candidate counts. No rows are changed and nothing is scheduled."""
    eligible = {}
    for table, column in (
        ("inbox_event", "status='materialized'"),
        ("message", "TRUE"),
        ("ai_draft", "TRUE"),
        ("audit_event", "TRUE"),
    ):
        n = conn.execute(
            sql.SQL("SELECT count(*) FROM public.{} WHERE {} AND created_at < clock_timestamp() - make_interval(days => %s)").format(
                sql.Identifier(table), sql.SQL(column)
            ),
            (RETENTION_DAYS[table],),
        ).fetchone()[0]
        eligible[table] = n
    return {
        "auto_delete": False,
        "policy_days": dict(RETENTION_DAYS),
        "eligible": eligible,
        "note": "dry-run only; owner/legal approval is required before any erasure",
    }
