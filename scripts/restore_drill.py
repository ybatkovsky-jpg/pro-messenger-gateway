"""Disposable PG16 source and empty target; DSNs via environment."""
from uuid import uuid4
import os, subprocess, tempfile, time, hashlib, json
from pathlib import Path
import psycopg
from psycopg import sql
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from backend.credentials import Keyring, CredentialError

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

def backup_key():
    try:
        key=bytes.fromhex(os.environ["BACKUP_KEY_HEX"])
        if len(key)!=32:raise ValueError()
        return key
    except (KeyError,ValueError):
        raise RuntimeError("valid backup key required") from None

def credential_key():
    raw=os.environ.get("CREDENTIAL_KEY_HEX")
    if raw is None:return os.urandom(32)
    try:
        key=bytes.fromhex(raw)
        if len(key)!=32:raise ValueError()
        return key
    except ValueError:
        raise RuntimeError("valid credential key required") from None

def restore_archive(encrypted,key,dst,dump):
    # Authenticate before creating plaintext or invoking PostgreSQL.
    plaintext=AESGCM(key).decrypt(encrypted[:12],encrypted[12:],b"gateway-backup-v1")
    dump.write_bytes(plaintext)
    try:
        subprocess.run(["pg_restore","--exit-on-error","--single-transaction","-d",dst,str(dump)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        raise RuntimeError("restore failed") from None
    finally:
        dump.unlink(missing_ok=True)

def main():
    if os.environ.get("GATEWAY_DISPOSABLE")!="YES":raise RuntimeError("disposable databases required")
    key=backup_key()
    src,dst=os.environ["BACKUP_SOURCE_DSN"],os.environ["BACKUP_TARGET_DSN"]
    if src==dst:raise RuntimeError("distinct databases required")
    if snapshot(dst):raise RuntimeError("target must be empty")
    marker, account = uuid4(), uuid4()
    synthetic = os.urandom(32)
    credential_key_value = credential_key()
    envelope = Keyring({1:credential_key_value},1).encrypt(marker,account,'telegram',synthetic)
    with psycopg.connect(src) as c:
        c.execute("INSERT INTO tenant(id,name) VALUES (%s,'synthetic recovery marker')",(marker,))
        c.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram',%s)",(marker,account,str(account)))
        c.execute("INSERT INTO encrypted_credential(tenant_id,account_id,provider,key_version,nonce,ciphertext) VALUES (%s,%s,'telegram',%s,%s,%s)",(marker,account,*envelope))
    marker_committed=time.time()
    expected=snapshot(src)
    if not expected:raise RuntimeError("source must contain migrated data")
    with tempfile.TemporaryDirectory() as tmp:
        dump=Path(tmp)/"source.dump"
        subprocess.run(["pg_dump","-Fc","-f",str(dump),src],check=True)
        backup_time=time.time()
        nonce=os.urandom(12)
        encrypted=nonce+AESGCM(key).encrypt(nonce,dump.read_bytes(),b"gateway-backup-v1")
        output=Path(os.environ["BACKUP_OUTPUT"])
        with os.fdopen(os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as f:
            f.write(encrypted)
            f.flush()
            os.fsync(f.fileno())
        dump.unlink()
        incident=time.time()
        start=time.monotonic()
        recovered=output.read_bytes()
        restore_archive(recovered,key,dst,dump)
        assert snapshot(dst)==expected
        with psycopg.connect(dst) as c:
            assert c.execute("SELECT name FROM tenant WHERE id=%s",(marker,)).fetchone()==("synthetic recovery marker",)
            assert c.execute("SELECT count(*) FROM pg_class WHERE relname IN ('tenant','message','outbox','inbox_event') AND relrowsecurity AND relforcerowsecurity").fetchone()==(4,)
            row=c.execute("SELECT key_version,nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s AND account_id=%s AND provider='telegram'",(marker,account)).fetchone()
            if Keyring({1:credential_key_value},1).decrypt(marker,account,'telegram',*row)!=synthetic:
                raise RuntimeError("credential recovery mismatch")
            try:
                Keyring({1:os.urandom(32)},1).decrypt(marker,account,'telegram',*row)
            except CredentialError:
                pass
            else:
                raise RuntimeError("wrong credential key accepted")
            # The restored database must still enforce FORCE RLS for the runtime role.
            c.execute("SET ROLE gateway_runtime")
            c.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(marker),))
            assert c.execute("SELECT count(*) FROM tenant").fetchone()[0]==1
            assert c.execute("SELECT count(*) FROM encrypted_credential").fetchone()[0]==1
            c.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(uuid4()),))
            assert c.execute("SELECT count(*) FROM tenant").fetchone()[0]==0
            assert c.execute("SELECT count(*) FROM encrypted_credential").fetchone()[0]==0
            c.execute("RESET ROLE")
        rto=time.monotonic()-start
        rpo=incident-marker_committed
        print(json.dumps({"tables":len(expected),"integrity":"match","synthetic_key_recovery":"match","wrong_credential_key":"denied","restored_runtime_isolation":"enforced","backup_sha256":hashlib.sha256(encrypted).hexdigest(),"rto_s":rto,"marker_rpo_s":rpo,"snapshot_age_s":incident-backup_time}))
        assert rto<=14400 and rpo<=86400
if __name__=="__main__":main()
