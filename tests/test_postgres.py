import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
from uuid import uuid4
import pytest
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from backend.migrate import migrate
from backend.tenant import tenant_transaction

DSN = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="real PostgreSQL DSN required")

@pytest.fixture(scope="module")
def db():
    name = "gateway_test_" + uuid4().hex
    login = "gateway_test_login_" + uuid4().hex
    password = secrets.token_urlsafe(32)
    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            dsn = make_conninfo(DSN, dbname=name)
            barrier = Barrier(2)
            def run():
                barrier.wait(timeout=15)
                return migrate(dsn, Path("migrations"))
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(run) for _ in range(2)]
                assert sorted(f.result(timeout=60) for f in futures) == [0, 1]
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB PASSWORD {} IN ROLE gateway_runtime").format(sql.Identifier(login), sql.Literal(password)))
            try:
                yield dsn, make_conninfo(dsn, user=login, password=password), login
            finally:
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))

@pytest.fixture(scope="module")
def seeded(db):
    a,b,account,chat,msg = [uuid4() for _ in range(5)]
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'A'),(%s,'B')",(a,b))
        for t in (a,b):
            conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','same')",(t,account))
            conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(t,account,chat))
            conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound','key','body')",(t,account,chat,msg))
            conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(t,msg))
    return a,b,account,chat,msg

def test_concurrent_migrate_and_repeat(db):
    assert migrate(db[0], Path("migrations")) == 0
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM schema_history").fetchone()[0] == 1

def test_rollback_and_checksum(db,tmp_path):
    p=tmp_path/"002_failure.sql"
    p.write_text("CREATE TABLE rollback_probe(id int); SELECT 1/0;")
    with pytest.raises(psycopg.Error):
        migrate(db[0],tmp_path)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT to_regclass('rollback_probe')").fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM schema_history WHERE version='002_failure.sql'").fetchone()[0]==0
    p.unlink()
    (tmp_path/"001_core.sql").write_text("SELECT 1;")
    with pytest.raises(RuntimeError,match="checksum"):
        migrate(db[0],tmp_path)

def test_runtime_role(db):
    with psycopg.connect(db[1]) as conn:
        assert conn.execute("SELECT current_user,session_user,pg_has_role(current_user,'gateway_runtime','MEMBER')").fetchone()==(db[2],db[2],True)
        assert conn.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()==(False,False)
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE tableowner IN (current_user,'gateway_runtime')").fetchone()[0]==0

TABLES = ["tenant","channel_account","conversation","message","outbox"]

@pytest.mark.parametrize("table",TABLES)
def test_cross_tenant_crud(db,seeded,table):
    a,b,account,chat,msg=seeded
    col="id" if table=="tenant" else "tenant_id"
    fields={"tenant":("name","INSERT INTO tenant VALUES (%s,'denied')",(uuid4(),)),
      "channel_account":("external_id","INSERT INTO channel_account VALUES (%s,%s,'telegram','denied')",(b,uuid4())),
      "conversation":("external_chat_id","INSERT INTO conversation VALUES (%s,%s,%s,'denied')",(b,account,uuid4())),
      "message":("body","INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound','denied','x')",(b,account,chat,uuid4())),
      "outbox":("status","INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(b,msg))}
    field,insert,args=fields[table]
    with psycopg.connect(db[1]) as conn:
        conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(a),))
        assert conn.execute(f"SELECT {col} FROM {table}").fetchall()==[(a,)]
        assert conn.execute(f"UPDATE {table} SET {field}={field} WHERE {col}=%s",(b,)).rowcount==0
        assert conn.execute(f"DELETE FROM {table} WHERE {col}=%s",(b,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute(insert,args)
        assert conn.execute(f"UPDATE {table} SET {field}={field} WHERE {col}=%s",(a,)).rowcount==1
    with psycopg.connect(db[0]) as conn:
        assert conn.execute(f"SELECT count(*) FROM {table} WHERE {col}=%s",(b,)).fetchone()[0]==1

def test_composite_fk(db,seeded):
    a,b,*_=seeded
    foreign=uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','foreign')",(b,foreign))
    with psycopg.connect(db[1]) as conn:
        conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(a),))
        with pytest.raises(psycopg.errors.ForeignKeyViolation),conn.transaction():
            conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(a,foreign,uuid4()))

def test_no_context_and_pool_reuse(db,seeded):
    a,b,*_=seeded
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        with tenant_transaction(pool,a) as conn:
            pid=conn.execute("SELECT pg_backend_pid()").fetchone()[0]
            assert conn.execute("SELECT id FROM tenant").fetchall()==[(a,)]
        with pool.connection() as conn:
            assert conn.execute("SELECT pg_backend_pid()").fetchone()[0]==pid
            for table in TABLES:
                assert conn.execute(f"SELECT * FROM {table}").fetchall()==[]
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute("INSERT INTO tenant VALUES (%s,'denied')",(uuid4(),))
        with tenant_transaction(pool,b) as conn:
            assert conn.execute("SELECT id FROM tenant").fetchall()==[(b,)]
