"""Requires an empty disposable PG16 target and local pg_restore/pg_dump."""
import os
import subprocess
import tempfile
from pathlib import Path
import psycopg
from scripts.restore_drill import snapshot, restore_archive
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def main():
    if os.environ.get("GATEWAY_DISPOSABLE") != "YES":
        raise RuntimeError("disposable target required")
    src, dst = os.environ["BACKUP_SOURCE_DSN"], os.environ["BACKUP_TARGET_DSN"]
    if src == dst or snapshot(src) or snapshot(dst):
        raise RuntimeError("two distinct empty disposable databases required")
    with psycopg.connect(src) as c:
        c.execute("CREATE TABLE public.a_restore_probe(id integer)")
        c.execute("CREATE TABLE public.z_restore_conflict(id integer)")
    with psycopg.connect(dst) as c:
        c.execute("CREATE TABLE public.z_restore_conflict(id integer)")
    before = snapshot(dst)
    with tempfile.TemporaryDirectory() as tmp:
        dump = Path(tmp)/"source.dump"
        subprocess.run(["pg_dump","-Fc","-f",str(dump),src],check=True)
        key, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
        encrypted = nonce + AESGCM(key).encrypt(nonce,dump.read_bytes(),b"gateway-backup-v1")
        dump.unlink()
        try:
            restore_archive(encrypted,key,dst,dump)
        except RuntimeError as exc:
            if str(exc) != "restore failed":
                raise
        else:
            raise RuntimeError("expected restore failure")
        if dump.exists() or snapshot(dst) != before:
            raise RuntimeError("restore rollback or cleanup failed")
    print("PG_RESTORE_FAILURE_ATOMIC_PASS")

if __name__ == "__main__":
    main()
