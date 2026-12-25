"""Privileged tenant erasure and deletion-ledger export/reapply.

Requires PRIVACY_ADMIN_DSN (migration/admin connection; never the runtime role).
Not imported by the application. Run only with owner/legal approval.
"""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID

import psycopg

from backend import privacy


def _dsn():
    dsn = os.environ.get("PRIVACY_ADMIN_DSN")
    if not dsn:
        raise SystemExit("PRIVACY_ADMIN_DSN is required")
    return dsn


def main(argv=None):
    parser = argparse.ArgumentParser(prog="privacy_delete")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preview")
    p.add_argument("--tenant", required=True)
    d = sub.add_parser("delete")
    d.add_argument("--tenant", required=True)
    d.add_argument("--request-key", required=True)
    d.add_argument("--reason", required=True)
    d.add_argument("--confirm", required=True, help="must be DELETE")
    e = sub.add_parser("export")
    e.add_argument("--out", required=True)
    r = sub.add_parser("reapply")
    r.add_argument("--ledger", required=True, help="JSON ledger exported before the backup")
    r.add_argument("--request-key", help="reapply only this request_key")
    a = sub.add_parser("retention-preview")
    a.set_defaults(cmd="retention-preview")
    args = parser.parse_args(argv)

    if args.cmd == "retention-preview":
        with psycopg.connect(_dsn()) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                result = privacy.retention_preview(conn)
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.cmd == "preview":
        with psycopg.connect(_dsn()) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                counts = privacy.tenant_table_counts(conn, args.tenant)
        print(json.dumps({"tenant": args.tenant, "counts": counts, "total": sum(counts.values()), "dry_run": True},
                         ensure_ascii=False))
        return
    if args.cmd == "delete":
        if args.confirm != "DELETE":
            raise SystemExit("--confirm DELETE is required")
        with psycopg.connect(_dsn()) as conn:
            with conn.transaction():
                result = privacy.delete_tenant(conn, args.tenant, args.request_key, args.reason)
        print(json.dumps(result, default=str, ensure_ascii=False))
        return
    if args.cmd == "export":
        with psycopg.connect(_dsn()) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                entries = privacy.export_ledger(conn)
        out = Path(args.out)
        out.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"entries": len(entries), "path": str(out)}, ensure_ascii=False))
        return
    if args.cmd == "reapply":
        entries = json.loads(Path(args.ledger).read_text(encoding="utf-8"))
        if args.request_key:
            entries = [e for e in entries if e["request_key"] == args.request_key]
        if not entries:
            raise SystemExit("no matching ledger entries")
        results = []
        with psycopg.connect(_dsn()) as conn:
            for entry in entries:
                with conn.transaction():
                    results.append(privacy.delete_tenant(
                        conn, entry["tenant_id"], entry["request_key"], entry["reason"],
                        ledger_id=UUID(entry["id"]),
                    ))
        print(json.dumps({"reapplied": results}, default=str, ensure_ascii=False))
        return
    raise SystemExit("unknown command")


if __name__ == "__main__":
    main()
