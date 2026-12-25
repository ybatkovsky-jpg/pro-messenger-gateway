"""Disposable PG16 source and empty target; DSNs via environment."""
import os, subprocess, tempfile, time, hashlib, json
from pathlib import Path
import psycopg
from psycopg import sql
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def snapshot(dsn):
    with psycopg.connect(dsn) as c:
        assert c.execute("SHOW server_version_num").fetchone()[0].startswith("16")
        tables=c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").fetchall()
        result={}
        for (table,) in tables:
            h=hashlib.sha256()
            count=0
            for (row,) in c.execute(sql.SQL("SELECT to_jsonb(t)::text FROM public.{} t ORDER BY to_jsonb(t)::text").format(sql.Identifier(table))):
                h.update(row.encode()+b"\n")
                count+=1
            result[table]=[count,h.hexdigest()]
        return result

def main():
    if os.environ.get("GATEWAY_DISPOSABLE")!="YES":raise RuntimeError("disposable databases required")
    src,dst=os.environ["BACKUP_SOURCE_DSN"],os.environ["BACKUP_TARGET_DSN"]
    if src==dst:raise RuntimeError("distinct databases required")
    if snapshot(dst):raise RuntimeError("target must be empty")
    expected=snapshot(src)
    if not expected:raise RuntimeError("source must contain migrated data")
    key=bytes.fromhex(os.environ["BACKUP_KEY_HEX"])
    if len(key)!=32:raise RuntimeError("32-byte backup key required")
    with tempfile.TemporaryDirectory() as tmp:
        dump=Path(tmp)/"source.dump"
        subprocess.run(["pg_dump","-Fc","-f",str(dump)],env=dict(os.environ,PGDATABASE=src),check=True)
        backup_time=time.time()
        nonce=os.urandom(12)
        encrypted=nonce+AESGCM(key).encrypt(nonce,dump.read_bytes(),b"gateway-backup-v1")
        output=Path(os.environ["BACKUP_OUTPUT"])
        with output.open("xb") as f:f.write(encrypted)
        dump.unlink()
        incident=time.time()
        start=time.monotonic()
        recovered=output.read_bytes()
        dump.write_bytes(AESGCM(key).decrypt(recovered[:12],recovered[12:],b"gateway-backup-v1"))
        subprocess.run(["pg_restore","--exit-on-error","-d",dst,str(dump)],check=True)
        assert snapshot(dst)==expected
        rto=time.monotonic()-start
        rpo=incident-backup_time
        print(json.dumps({"tables":len(expected),"integrity":"match","backup_sha256":hashlib.sha256(encrypted).hexdigest(),"rto_s":rto,"snapshot_age_s":rpo}))
        assert rto<=14400 and rpo<=86400
if __name__=="__main__":main()
