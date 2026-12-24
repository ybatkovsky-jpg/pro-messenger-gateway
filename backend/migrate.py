"""Run trusted SQL migrations using a dedicated migration connection."""
import hashlib
import os
from pathlib import Path
import psycopg

LOCK_ID = 718202601

def migrate(dsn: str, directory: Path) -> int:
    applied = 0
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            with conn.transaction():
                conn.execute("CREATE TABLE IF NOT EXISTS schema_history (version text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())")
            for path in sorted(directory.glob("[0-9]*.sql")):
                raw = path.read_bytes()
                checksum = hashlib.sha256(raw).hexdigest()
                with conn.transaction():
                    row = conn.execute("SELECT checksum FROM schema_history WHERE version=%s", (path.name,)).fetchone()
                    if row:
                        if row[0] != checksum:
                            raise RuntimeError(f"Migration checksum mismatch: {path.name}")
                        continue
                    conn.execute(raw.decode("utf-8"))
                    conn.execute("INSERT INTO schema_history(version,checksum) VALUES (%s,%s)", (path.name, checksum))
                    applied += 1
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    return applied

if __name__ == "__main__":
    print(f"Applied migrations: {migrate(os.environ['MIGRATION_DATABASE_URL'], Path('migrations'))}")
