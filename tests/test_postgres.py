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
                assert sorted(f.result(timeout=60) for f in futures) == [0, 3]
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
            conn.execute("INSERT INTO inbox_event(tenant_id,id,account_id,provider,event_key,payload,payload_hash) VALUES (%s,%s,%s,'telegram','seed','{}',%s)",(t,uuid4(),account,"0"*64))
            conn.execute("INSERT INTO delivery_attempt(tenant_id,message_id,lease_token,attempt,status) VALUES (%s,%s,%s,1,'accepted')",(t,msg,uuid4()))
    return a,b,account,chat,msg

def test_concurrent_migrate_and_repeat(db):
    assert migrate(db[0], Path("migrations")) == 0
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM schema_history").fetchone()[0] == 3

def test_rollback_and_checksum(db,tmp_path):
    p=tmp_path/"004_failure.sql"
    p.write_text("CREATE TABLE rollback_probe(id int); SELECT 1/0;")
    with pytest.raises(psycopg.Error):
        migrate(db[0],tmp_path)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT to_regclass('rollback_probe')").fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM schema_history WHERE version='004_failure.sql'").fetchone()[0]==0
    p.unlink()
    (tmp_path/"001_core.sql").write_text("SELECT 1;")
    with pytest.raises(RuntimeError,match="checksum"):
        migrate(db[0],tmp_path)

def test_runtime_role(db):
    with psycopg.connect(db[1]) as conn:
        assert conn.execute("SELECT current_user,session_user,pg_has_role(current_user,'gateway_runtime','MEMBER')").fetchone()==(db[2],db[2],True)
        assert conn.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()==(False,False)
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE tableowner IN (current_user,'gateway_runtime')").fetchone()[0]==0

TABLES = ["tenant","channel_account","conversation","message","outbox","inbox_event","delivery_attempt"]

@pytest.mark.parametrize("table",TABLES)
def test_cross_tenant_crud(db,seeded,table):
    a,b,account,chat,msg=seeded
    col="id" if table=="tenant" else "tenant_id"
    fields={"tenant":("name","INSERT INTO tenant VALUES (%s,'denied')",(uuid4(),)),
      "channel_account":("external_id","INSERT INTO channel_account VALUES (%s,%s,'telegram','denied')",(b,uuid4())),
      "conversation":("external_chat_id","INSERT INTO conversation VALUES (%s,%s,%s,'denied')",(b,account,uuid4())),
      "message":("body","INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound','denied','x')",(b,account,chat,uuid4())),
      "outbox":("status","INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(b,msg)),
      "inbox_event":("status","INSERT INTO inbox_event(tenant_id,id,account_id,provider,event_key,payload,payload_hash) VALUES (%s,%s,%s,'telegram','denied','{}',%s)",(b,uuid4(),account,"0"*64)),
      "delivery_attempt":("status","INSERT INTO delivery_attempt(tenant_id,message_id,lease_token,attempt,status) VALUES (%s,%s,%s,2,'accepted')",(b,msg,uuid4()))}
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


def test_queue_atomic_and_concurrent(db,seeded):
    from backend.queue import receive, materialize, PayloadConflict
    a,b,account,chat,msg=seeded
    with ConnectionPool(db[1],min_size=2,max_size=4) as pool:
        barrier=Barrier(2)
        def run():
            barrier.wait(timeout=10)
            return receive(pool,a,account,"telegram","event-queue",{"text":"hello"})
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures=[ex.submit(run) for _ in range(2)]
            results=[f.result(timeout=30) for f in futures]
        assert sorted(x[1] for x in results)==[False,True]
        event=results[0][0]
        assert event==results[1][0]
        with pytest.raises(PayloadConflict):
            receive(pool,a,account,"telegram","event-queue",{"text":"changed"})
        second=uuid4()
        with tenant_transaction(pool,a) as conn:
            conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','second')",(a,second))
            before=conn.execute("SELECT (SELECT count(*) FROM message),(SELECT count(*) FROM outbox)").fetchone()
        other,created=receive(pool,a,second,"telegram","event-queue",{"text":"different bot"})
        assert created and other!=event
        with pytest.raises(ValueError,match="account mismatch"):
            materialize(pool,a,event,second,chat,"hello")
        def fail():
            raise RuntimeError("injected")
        with pytest.raises(RuntimeError,match="injected"):
            materialize(pool,a,event,account,chat,"hello",fail)
        with tenant_transaction(pool,a) as conn:
            assert conn.execute("SELECT count(*) FROM message WHERE idempotency_key=%s",(str(event),)).fetchone()[0]==0
            assert conn.execute("SELECT (SELECT count(*) FROM message),(SELECT count(*) FROM outbox)").fetchone()==before
            assert conn.execute("SELECT status FROM inbox_event WHERE id=%s",(event,)).fetchone()[0]=="pending"
        created_message=materialize(pool,a,event,account,chat,"hello")
        assert created_message
        with tenant_transaction(pool,a) as conn:
            assert conn.execute("SELECT (SELECT count(*) FROM message),(SELECT count(*) FROM outbox)").fetchone()==tuple(n+1 for n in before)
            assert conn.execute("SELECT m.id FROM message m JOIN outbox o ON (m.tenant_id,m.id)=(o.tenant_id,o.message_id) WHERE m.id=%s",(created_message,)).fetchone()==(created_message,)
        assert materialize(pool,a,event,account,chat,"hello") is None

def test_worker_claim_fencing_and_retry(db):
    from backend.queue import receive,materialize,claim,finish,work_once,MAX_ATTEMPTS
    t,account,chat=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'worker')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','worker')",(t,account))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(t,account,chat))
    with ConnectionPool(db[1],min_size=2,max_size=4) as pool:
        event,_=receive(pool,t,account,"telegram","worker",{})
        message=materialize(pool,t,event,account,chat,"body")
        barrier=Barrier(2)
        def run():
            barrier.wait(timeout=10)
            return claim(pool,t)
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures=[ex.submit(run) for _ in range(2)]
            jobs=[f.result(timeout=30) for f in futures]
        assert sum(j is not None for j in jobs)==1
        job=next(j for j in jobs if j)
        assert finish(pool,t,job,"retry",10)
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status,finished_at IS NOT NULL FROM delivery_attempt WHERE message_id=%s",(message,)).fetchone()==("retry",True)
        assert not finish(pool,t,job,"accepted")
        assert claim(pool,t) is None
        for i in range(2,MAX_ATTEMPTS+1):
            with tenant_transaction(pool,t) as conn:
                conn.execute("UPDATE outbox SET next_attempt_at=now()")
            job=claim(pool,t)
            assert job[2]==i
            assert finish(pool,t,job,"retry")
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status FROM outbox").fetchone()[0]=="failed"
            assert conn.execute("SELECT attempt,status,finished_at IS NOT NULL FROM delivery_attempt WHERE message_id=%s ORDER BY attempt",(message,)).fetchall()==[(i,"retry" if i<MAX_ATTEMPTS else "failed",True) for i in range(1,MAX_ATTEMPTS+1)]
        event,_=receive(pool,t,account,"telegram","expiry",{})
        materialize(pool,t,event,account,chat,"body")
        job=claim(pool,t)
        with tenant_transaction(pool,t) as conn:
            conn.execute("UPDATE outbox SET lease_expires_at=now()-interval '1 second' WHERE status='processing'")
        assert claim(pool,t) is None
        assert not finish(pool,t,job,"accepted")
        event,_=receive(pool,t,account,"telegram","timeout",{})
        materialize(pool,t,event,account,chat,"body")
        def sender(message):
            with tenant_transaction(pool,t) as conn:
                conn.execute("SELECT * FROM outbox WHERE message_id=%s FOR UPDATE NOWAIT",(message,))
            raise TimeoutError()
        assert work_once(pool,t,sender)
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*) FROM outbox WHERE status='uncertain'").fetchone()[0]==2


def test_worker_accepted(db):
    from backend.queue import receive,materialize,claim,work_once
    t,account,chat=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'accepted')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','accepted')",(t,account))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(t,account,chat))
    with ConnectionPool(db[1],min_size=1,max_size=2) as pool:
        event,_=receive(pool,t,account,"telegram","accepted",{})
        message=materialize(pool,t,event,account,chat,"body")
        calls=[]
        def sender(mid):
            calls.append(mid)
            return "accepted",0
        assert work_once(pool,t,sender)
        assert calls==[message]
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status,attempts,lease_token,lease_expires_at FROM outbox").fetchone()==("accepted",1,None,None)
            assert conn.execute("SELECT attempt,status,finished_at IS NOT NULL FROM delivery_attempt").fetchall()==[(1,"accepted",True)]
        assert claim(pool,t) is None
        assert not work_once(pool,t,sender)
        assert calls==[message]


@pytest.fixture(scope="module")
def identities(db,seeded):
    a,b,*_=seeded
    users={role:uuid4() for role in ("owner","admin","operator","auditor","service","disabled","nonmember","inactive")}
    with psycopg.connect(db[0]) as conn:
        for role,user in users.items():
            conn.execute("INSERT INTO app_user VALUES (%s,%s)",(user,role!="inactive"))
            if role!="nonmember":
                conn.execute("INSERT INTO membership VALUES (%s,%s,%s,%s)",(a,user,role if role not in ("disabled","inactive") else "operator",role!="disabled"))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(b,users["nonmember"]))
    return users

@pytest.mark.parametrize("role,allowed",[
    ("owner",{"tenant.read","conversation.read","message.read","message.send","account.manage","membership.manage"}),
    ("admin",{"tenant.read","conversation.read","message.read","message.send","account.manage"}),
    ("operator",{"conversation.read","message.read","message.send"}),
    ("auditor",{"tenant.read","conversation.read","message.read"}),
    ("service",{"queue.receive","queue.process"}),
])
def test_authorization_matrix(db,seeded,identities,role,allowed):
    from backend.auth import authorized_transaction,AccessDenied
    a,b,*_=seeded
    actions={"tenant.read","conversation.read","message.read","message.send","account.manage","membership.manage","queue.receive","queue.process","unknown"}
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        for action in actions:
            if action in allowed:
                with authorized_transaction(pool,identities[role],a,action) as conn:
                    assert conn.execute("SELECT current_setting('gateway.tenant_id')").fetchone()[0]==str(a)
                    assert conn.execute("SELECT id FROM tenant").fetchall()==[(a,)]
            else:
                with pytest.raises(AccessDenied):
                    with authorized_transaction(pool,identities[role],a,action):
                        pytest.fail("unexpected allow")
        with pytest.raises(AccessDenied):
            with authorized_transaction(pool,identities[role],b,next(iter(allowed))):
                pytest.fail("cross tenant")
        with pool.connection() as conn:
            assert conn.execute("SELECT * FROM tenant").fetchall()==[]
            assert conn.execute("SELECT * FROM membership").fetchall()==[]
            assert conn.execute("SELECT * FROM app_user").fetchall()==[]

@pytest.mark.parametrize("role",["disabled","nonmember","inactive"])
def test_membership_denied(db,seeded,identities,role):
    from backend.auth import authorized_transaction,AccessDenied
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        with pytest.raises(AccessDenied):
            with authorized_transaction(pool,identities[role],seeded[0],"message.read"):
                pytest.fail("unexpected allow")

def test_identity_rls_and_escalation(db,seeded,identities):
    from backend.auth import authorized_transaction
    a,b,*_=seeded
    user=identities["operator"]
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        with authorized_transaction(pool,user,a,"message.read") as conn:
            assert conn.execute("SELECT id FROM app_user").fetchall()==[(user,)]
            assert conn.execute("SELECT tenant_id,user_id,role FROM membership").fetchall()==[(a,user,"operator")]
            for statement,args in [
                ("UPDATE membership SET role='owner' WHERE user_id=%s",(user,)),
                ("DELETE FROM membership WHERE user_id=%s",(user,)),
                ("INSERT INTO membership VALUES (%s,%s,'owner',true)",(b,user)),
                ("UPDATE app_user SET active=false WHERE id=%s",(user,)),
                ("DELETE FROM app_user WHERE id=%s",(user,)),
                ("INSERT INTO app_user VALUES (%s,true)",(uuid4(),)),
            ]:
                with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                    conn.execute(statement,args)
