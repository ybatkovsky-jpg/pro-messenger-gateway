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
from contextlib import contextmanager
@contextmanager
def tenant_transaction(pool,tenant):
    # Test-only fixture/oracle access, never application code.
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
            yield conn

def service_identity(db,tenant):
    user=uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(user,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'service',true)",(tenant,user))
    return user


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
                assert sorted(f.result(timeout=60) for f in futures) == [0, 29]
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
        assert conn.execute("SELECT count(*) FROM schema_history").fetchone()[0] == 29

def test_rollback_and_checksum(db,tmp_path):
    p=tmp_path/"028_failure.sql"
    p.write_text("CREATE TABLE rollback_probe(id int); SELECT 1/0;")
    with pytest.raises(psycopg.Error):
        migrate(db[0],tmp_path)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT to_regclass('rollback_probe')").fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM schema_history WHERE version='028_failure.sql'").fetchone()[0]==0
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
    user=service_identity(db,a)
    with ConnectionPool(db[1],min_size=2,max_size=4) as pool:
        barrier=Barrier(2)
        def run():
            barrier.wait(timeout=10)
            return receive(pool,user,a,account,"telegram","event-queue",{"text":"hello"})
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures=[ex.submit(run) for _ in range(2)]
            results=[f.result(timeout=30) for f in futures]
        assert sorted(x[1] for x in results)==[False,True]
        event=results[0][0]
        assert event==results[1][0]
        with pytest.raises(PayloadConflict):
            receive(pool,user,a,account,"telegram","event-queue",{"text":"changed"})
        second=uuid4()
        with tenant_transaction(pool,a) as conn:
            conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','second')",(a,second))
            before=conn.execute("SELECT (SELECT count(*) FROM message),(SELECT count(*) FROM outbox)").fetchone()
        other,created=receive(pool,user,a,second,"telegram","event-queue",{"text":"different bot"})
        assert created and other!=event
        with pytest.raises(ValueError,match="account mismatch"):
            materialize(pool,user,a,event,second,chat,"hello")
        def fail():
            raise RuntimeError("injected")
        with pytest.raises(RuntimeError,match="injected"):
            materialize(pool,user,a,event,account,chat,"hello",fail)
        with tenant_transaction(pool,a) as conn:
            assert conn.execute("SELECT count(*) FROM message WHERE idempotency_key=%s",(str(event),)).fetchone()[0]==0
            assert conn.execute("SELECT (SELECT count(*) FROM message),(SELECT count(*) FROM outbox)").fetchone()==before
            assert conn.execute("SELECT status FROM inbox_event WHERE id=%s",(event,)).fetchone()[0]=="pending"
        created_message=materialize(pool,user,a,event,account,chat,"hello")
        assert created_message
        with tenant_transaction(pool,a) as conn:
            assert conn.execute("SELECT (SELECT count(*) FROM message),(SELECT count(*) FROM outbox)").fetchone()==tuple(n+1 for n in before)
            assert conn.execute("SELECT m.id FROM message m JOIN outbox o ON (m.tenant_id,m.id)=(o.tenant_id,o.message_id) WHERE m.id=%s",(created_message,)).fetchone()==(created_message,)
        assert materialize(pool,user,a,event,account,chat,"hello") is None

def test_worker_claim_fencing_and_retry(db):
    from backend.queue import receive,materialize,claim,finish,work_once,MAX_ATTEMPTS
    t,account,chat=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'worker')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','worker')",(t,account))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(t,account,chat))
    user=service_identity(db,t)
    with ConnectionPool(db[1],min_size=2,max_size=4) as pool:
        event,_=receive(pool,user,t,account,"telegram","worker",{})
        message=materialize(pool,user,t,event,account,chat,"body")
        barrier=Barrier(2)
        def run():
            barrier.wait(timeout=10)
            return claim(pool,user,t)
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures=[ex.submit(run) for _ in range(2)]
            jobs=[f.result(timeout=30) for f in futures]
        assert sum(j is not None for j in jobs)==1
        job=next(j for j in jobs if j)
        assert finish(pool,user,t,job,"retry",10)
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status,finished_at IS NOT NULL FROM delivery_attempt WHERE message_id=%s",(message,)).fetchone()==("retry",True)
        assert not finish(pool,user,t,job,"accepted")
        assert claim(pool,user,t) is None
        for i in range(2,MAX_ATTEMPTS+1):
            with tenant_transaction(pool,t) as conn:
                conn.execute("UPDATE outbox SET next_attempt_at=now()")
            job=claim(pool,user,t)
            assert job[2]==i
            assert finish(pool,user,t,job,"retry")
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status FROM outbox").fetchone()[0]=="failed"
            assert conn.execute("SELECT attempt,status,finished_at IS NOT NULL FROM delivery_attempt WHERE message_id=%s ORDER BY attempt",(message,)).fetchall()==[(i,"retry" if i<MAX_ATTEMPTS else "failed",True) for i in range(1,MAX_ATTEMPTS+1)]
        event,_=receive(pool,user,t,account,"telegram","expiry",{})
        materialize(pool,user,t,event,account,chat,"body")
        job=claim(pool,user,t)
        with tenant_transaction(pool,t) as conn:
            conn.execute("UPDATE outbox SET lease_expires_at=now()-interval '1 second' WHERE status='processing'")
        assert claim(pool,user,t) is None
        assert not finish(pool,user,t,job,"accepted")
        event,_=receive(pool,user,t,account,"telegram","timeout",{})
        materialize(pool,user,t,event,account,chat,"body")
        def sender(message):
            with tenant_transaction(pool,t) as conn:
                conn.execute("SELECT * FROM outbox WHERE message_id=%s FOR UPDATE NOWAIT",(message,))
            raise TimeoutError()
        assert work_once(pool,user,t,sender)
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*) FROM outbox WHERE status='uncertain'").fetchone()[0]==2


def test_worker_accepted(db):
    from backend.queue import receive,materialize,claim,work_once
    t,account,chat=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'accepted')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','accepted')",(t,account))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(t,account,chat))
    user=service_identity(db,t)
    with ConnectionPool(db[1],min_size=1,max_size=2) as pool:
        event,_=receive(pool,user,t,account,"telegram","accepted",{})
        message=materialize(pool,user,t,event,account,chat,"body")
        calls=[]
        def sender(mid):
            calls.append(mid)
            return "accepted",0
        assert work_once(pool,user,t,sender)
        assert calls==[message]
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status,attempts,lease_token,lease_expires_at FROM outbox").fetchone()==("accepted",1,None,None)
            assert conn.execute("SELECT attempt,status,finished_at IS NOT NULL FROM delivery_attempt").fetchall()==[(1,"accepted",True)]
        assert claim(pool,user,t) is None
        assert not work_once(pool,user,t,sender)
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
        conn.execute("INSERT INTO membership_account VALUES (%s,%s,%s)",(a,users["operator"],seeded[2]))
    return users

@pytest.mark.parametrize("role,allowed",[
    ("owner",{"tenant.read","conversation.read","message.read","message.send","account.manage","membership.manage","credential.manage","audit.read","audit.write","consent.manage","consent.read"}),
    ("admin",{"tenant.read","conversation.read","message.read","message.send","account.manage","credential.manage","audit.read","audit.write","consent.manage","consent.read"}),
    ("operator",{"conversation.read","message.read","message.send","consent.read"}),
    ("auditor",{"tenant.read","conversation.read","message.read","audit.read","consent.read"}),
    ("service",{"queue.receive","queue.process","credential.read","audit.write"}),
])
def test_authorization_matrix(db,seeded,identities,role,allowed):
    from backend.auth import _authorized_transaction,AccessDenied
    a,b,*_=seeded
    actions={"tenant.read","conversation.read","message.read","message.send","account.manage","membership.manage","queue.receive","queue.process","credential.manage","credential.read","audit.read","audit.write","consent.manage","consent.read","unknown"}
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        for action in actions:
            if action in allowed:
                with _authorized_transaction(pool,identities[role],a,action,seeded[2]) as conn:
                    assert conn.execute("SELECT current_setting('gateway.tenant_id')").fetchone()[0]==str(a)
                    assert conn.execute("SELECT id FROM tenant").fetchall()==[(a,)]
            else:
                with pytest.raises(AccessDenied):
                    with _authorized_transaction(pool,identities[role],a,action):
                        pytest.fail("unexpected allow")
        with pytest.raises(AccessDenied):
            with _authorized_transaction(pool,identities[role],b,next(iter(allowed))):
                pytest.fail("cross tenant")
        with pool.connection() as conn:
            assert conn.execute("SELECT * FROM tenant").fetchall()==[]
            assert conn.execute("SELECT * FROM membership").fetchall()==[]
            assert conn.execute("SELECT * FROM app_user").fetchall()==[]

@pytest.mark.parametrize("role",["disabled","nonmember","inactive"])
def test_membership_denied(db,seeded,identities,role):
    from backend.auth import _authorized_transaction,AccessDenied
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        with pytest.raises(AccessDenied):
            with _authorized_transaction(pool,identities[role],seeded[0],"message.read"):
                pytest.fail("unexpected allow")

def test_identity_rls_and_escalation(db,seeded,identities):
    from backend.auth import _authorized_transaction
    a,b,*_=seeded
    user=identities["operator"]
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        with _authorized_transaction(pool,user,a,"message.read",seeded[2]) as conn:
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


@pytest.mark.parametrize("role",["owner","admin","operator","auditor"])
def test_public_queue_denied(db,seeded,identities,role):
    from backend.auth import AccessDenied
    from backend.queue import receive,materialize,claim,finish,work_once
    a,b,account,chat,msg=seeded
    user=identities[role]
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        for call in [
            lambda:receive(pool,user,a,account,"telegram","denied",{}),
            lambda:materialize(pool,user,a,uuid4(),account,chat,"denied"),
            lambda:claim(pool,user,a),
            lambda:finish(pool,user,a,(msg,uuid4(),1),"accepted"),
            lambda:work_once(pool,user,a,lambda _:pytest.fail("sender called")),
        ]:
            with pytest.raises(AccessDenied):
                call()
        with pool.connection() as conn:
            assert conn.execute("SELECT * FROM tenant").fetchall()==[]

def test_public_account_scope(db,seeded,identities):
    from backend.auth import AccessDenied,read_messages,send_message,create_account
    a,b,account,chat,msg=seeded
    other=uuid4()
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        create_account(pool,identities["admin"],a,other,"telegram","scope-other")
        assert read_messages(pool,identities["operator"],a,account)
        for role in ("operator","auditor","service"):
            with pytest.raises(AccessDenied):
                create_account(pool,identities[role],a,uuid4(),"telegram","denied")
        with pytest.raises(AccessDenied):
            read_messages(pool,identities["operator"],a,other)
        with pytest.raises(AccessDenied):
            send_message(pool,identities["operator"],a,other,chat,"denied","denied")
        for role in ("auditor","service"):
            with pytest.raises(AccessDenied):
                send_message(pool,identities[role],a,account,chat,"denied","denied")
        with pytest.raises(AccessDenied):
            read_messages(pool,identities["service"],a,account)
        assert send_message(pool,identities["operator"],a,account,chat,"allowed","scope-allowed")
        with pool.connection() as conn:
            assert conn.execute("SELECT * FROM membership_account").fetchall()==[]


def test_membership_account_rls_scope(db,seeded,identities):
    from backend.auth import _authorized_transaction
    a,b,account,chat,msg=seeded
    operator=identities["operator"]
    foreign_user=identities["nonmember"]
    foreign_account=uuid4()
    with psycopg.connect(db[0]) as admin:
        admin.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','foreign-tenant')",(b,foreign_account))
        admin.execute("INSERT INTO membership_account VALUES (%s,%s,%s)",(b,foreign_user,foreign_account))
        other_account=uuid4()
        admin.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','other-account')",(a,other_account))
        admin.execute("INSERT INTO membership VALUES (%s,%s,'operator',true)",(a,foreign_user))
        admin.execute("INSERT INTO membership_account VALUES (%s,%s,%s)",(a,foreign_user,other_account))
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        with _authorized_transaction(pool,operator,a,"message.read",account) as conn:
            assert conn.execute("SELECT tenant_id,user_id,account_id FROM membership_account").fetchall()==[(a,operator,account)]
        with _authorized_transaction(pool,foreign_user,b,"tenant.read") as conn:
            assert conn.execute("SELECT tenant_id,user_id,account_id FROM membership_account").fetchall()==[(b,foreign_user,foreign_account)]
        with pool.connection() as conn:
            assert conn.execute("SELECT * FROM membership_account").fetchall()==[]


def test_credentials_and_audit(db,seeded,identities):
    from backend.credentials import Keyring,store,load,rotate
    from backend.audit import record,read
    from backend.auth import AccessDenied
    a,b,account,chat,msg=seeded
    owner,service=identities["owner"],identities["service"]
    key1,key2=secrets.token_bytes(32),secrets.token_bytes(32)
    ring=Keyring({1:key1},1)
    secret=secrets.token_bytes(32)
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        store(pool,owner,a,account,"telegram",ring,secret)
        assert load(pool,service,a,account,"telegram",ring)==secret
        rotate(pool,owner,a,account,"telegram",Keyring({1:key1,2:key2},2))
        assert load(pool,service,a,account,"telegram",Keyring({2:key2},2))==secret
        event=record(pool,service,a,"credential.read",account,"success",uuid4())
        for role in ("owner","admin","auditor"):
            assert event in {row[0] for row in read(pool,identities[role],a)}
        for role in ("operator","service"):
            with pytest.raises(AccessDenied):
                read(pool,identities[role],a)
        for role in ("operator","auditor"):
            with pytest.raises(AccessDenied):
                store(pool,identities[role],a,account,"telegram",ring,secret)
            with pytest.raises(AccessDenied):
                record(pool,identities[role],a,"credential.read",account,"success",uuid4())
        with pytest.raises(AccessDenied):
            load(pool,service,b,account,"telegram",ring)
    with psycopg.connect(db[0]) as conn:
        v,n,c=conn.execute("SELECT key_version,nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s",(a,)).fetchone()
        assert v==2 and len(n)==12 and secret not in c
    with psycopg.connect(db[1]) as conn:
        conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(a),))
        conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(service),))
        assert (event,) in conn.execute("SELECT id FROM audit_event").fetchall()
        conn.execute("INSERT INTO audit_event(tenant_id,id,actor_id,action,target_id,result,request_id) VALUES (%s,%s,%s,'queue.process',%s,'success',%s)",(a,uuid4(),service,account,uuid4()))
        for statement in ("UPDATE audit_event SET result='failed'","DELETE FROM audit_event","TRUNCATE audit_event"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute(statement)


def test_new_table_rls(db,seeded,identities):
    a,b,account,chat,msg=seeded
    actor=identities["service"]
    other=identities["nonmember"]
    with psycopg.connect(db[0]) as admin:
        admin.execute("INSERT INTO encrypted_credential VALUES (%s,%s,'telegram',1,%s,%s)",(b,account,secrets.token_bytes(12),secrets.token_bytes(32)))
        admin.execute("INSERT INTO audit_event(tenant_id,id,actor_id,action,target_id,result,request_id) VALUES (%s,%s,%s,'queue.process',%s,'success',%s)",(b,uuid4(),other,account,uuid4()))
    with psycopg.connect(db[1]) as conn:
        for table in ("encrypted_credential","audit_event"):
            assert conn.execute(f"SELECT * FROM {table}").fetchall()==[]
        conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(a),))
        conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(actor),))
        for table in ("encrypted_credential","audit_event"):
            assert conn.execute(f"SELECT * FROM {table} WHERE tenant_id=%s",(b,)).fetchall()==[]
        assert conn.execute("UPDATE encrypted_credential SET key_version=2 WHERE tenant_id=%s",(b,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO encrypted_credential VALUES (%s,%s,'telegram',1,%s,%s)",(b,account,secrets.token_bytes(12),secrets.token_bytes(32)))
        for tenant,user in ((b,actor),(a,identities["owner"])):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute("INSERT INTO audit_event(tenant_id,id,actor_id,action,target_id,result,request_id) VALUES (%s,%s,%s,'queue.process',%s,'success',%s)",(tenant,uuid4(),user,account,uuid4()))

def test_audit_business_atomicity(db,seeded,identities,monkeypatch):
    from backend.auth import create_account,send_message
    from backend.audit import read
    from backend.queue import receive,materialize
    import backend.audit
    a,b,account,chat,msg=seeded
    owner,service=identities["owner"],identities["service"]
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        new=uuid4()
        create_account(pool,owner,a,new,"telegram","audit-account")
        mid=send_message(pool,owner,a,account,chat,"private body","audit-message")
        event,_=receive(pool,service,a,account,"telegram","audit-event",{})
        processed=materialize(pool,service,a,event,account,chat,"private body")
        pairs={(row[2],row[3]) for row in read(pool,owner,a)}
        assert {("account.manage",new),("message.send",mid),("queue.receive",event),("queue.process",processed)} <= pairs
        def fail(*args,**kwargs):
            raise RuntimeError("audit unavailable")
        monkeypatch.setattr(backend.audit,"_append",fail)
        denied=uuid4()
        with pytest.raises(RuntimeError,match="audit unavailable"):
            create_account(pool,owner,a,denied,"telegram","rollback-account")
        with psycopg.connect(db[0]) as admin:
            assert admin.execute("SELECT id FROM channel_account WHERE tenant_id=%s AND id=%s",(a,denied)).fetchone() is None


def test_consent_lifecycle(db,seeded,identities):
    from backend.consent import grant,revoke,check,ConsentError
    from backend.auth import send_proactive,send_message,AccessDenied
    from backend.audit import read
    a,b,account,chat,msg=seeded
    owner,operator=identities["owner"],identities["operator"]
    def counts():
        with psycopg.connect(db[0]) as conn:
            return tuple(conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(a,)).fetchone()[0] for table in ("message","outbox"))
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        def deny(scope):
            before=counts()
            with pytest.raises(ConsentError):
                send_proactive(pool,operator,a,account,chat,"private","consent-denied",scope)
            assert counts()==before
        deny("marketing")
        foreign=grant(pool,identities["nonmember"],b,account,"telegram","chat","marketing","written")
        deny("marketing")
        first=grant(pool,owner,a,account,"telegram","chat","marketing","explicit_opt_in")
        assert grant(pool,owner,a,account,"telegram","chat","marketing","written")==first
        assert check(pool,operator,a,account,"telegram","chat","marketing")
        deny("service_updates")
        before=counts()
        assert send_proactive(pool,operator,a,account,chat,"private","consent-allowed","marketing")
        assert counts()==tuple(x+1 for x in before)
        assert revoke(pool,owner,a,account,"telegram","chat","marketing")
        assert not check(pool,operator,a,account,"telegram","chat","marketing")
        deny("marketing")
        assert send_message(pool,operator,a,account,chat,"reply","consent-reactive")
        second=grant(pool,owner,a,account,"telegram","chat","marketing","written")
        assert second!=first
        pairs={(row[2],row[3]) for row in read(pool,owner,a)}
        assert {("consent.grant",first),("consent.revoke",first),("consent.grant",second)} <= pairs
        assert ("consent.grant",foreign) not in pairs
        for role in ("operator","auditor","service"):
            with pytest.raises(AccessDenied):
                revoke(pool,identities[role],a,account,"telegram","chat","marketing")
        with pytest.raises(AccessDenied):
            check(pool,identities["service"],a,account,"telegram","chat","marketing")
    with psycopg.connect(db[0]) as conn:
        assert set(conn.execute("SELECT id,revoked_at IS NOT NULL FROM consent WHERE tenant_id=%s",(a,)).fetchall())=={(first,True),(second,False)}

def test_consent_rls_and_rollback(db,seeded,identities,monkeypatch):
    from backend.consent import grant,revoke
    import backend.consent
    a,b,account,chat,msg=seeded
    owner=identities["owner"]
    with ConnectionPool(db[1],min_size=1,max_size=1) as pool:
        cid=grant(pool,owner,a,account,"telegram","rollback-subject","marketing","written")
        def fail(*args,**kwargs):
            raise RuntimeError("audit unavailable")
        monkeypatch.setattr(backend.consent,"_append",fail)
        with pytest.raises(RuntimeError):
            revoke(pool,owner,a,account,"telegram","rollback-subject","marketing")
        with pytest.raises(RuntimeError):
            grant(pool,owner,a,account,"telegram","rollback-new","marketing","written")
        with pool.connection() as conn:
            assert conn.execute("SELECT * FROM consent").fetchall()==[]
        with tenant_transaction(pool,a) as conn:
            assert conn.execute("SELECT revoked_at FROM consent WHERE id=%s",(cid,)).fetchone()==(None,)
            assert conn.execute("SELECT * FROM consent WHERE external_subject_id='rollback-new'").fetchall()==[]
            assert conn.execute("SELECT * FROM consent WHERE tenant_id=%s",(b,)).fetchall()==[]
            assert conn.execute("UPDATE consent SET revoked_at=now() WHERE tenant_id=%s",(b,)).rowcount==0
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute("INSERT INTO consent(tenant_id,id,account_id,provider,external_subject_id,scope,source) VALUES (%s,%s,%s,'telegram','denied','marketing','written')",(b,uuid4(),account))
            for statement in ("DELETE FROM consent","TRUNCATE consent","UPDATE consent SET source='written'"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                    conn.execute(statement)


@pytest.mark.parametrize("status,expected",[(200,"accepted"),(429,"pending"),(503,"pending"),(400,"failed"),(401,"failed"),(403,"failed"),(404,"failed"),(0,"uncertain")])
def test_telegram_outbound(db,status,expected):
    import httpx
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    from backend.credentials import Keyring,store
    from backend.auth import send_message
    t,account,chat,owner=uuid4(),uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'telegram')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','bot')",(t,account))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'12345')",(t,account,chat))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
    service=service_identity(db,t)
    ring=Keyring({1:secrets.token_bytes(32)},1)
    token=("123:"+secrets.token_hex(16)).encode()
    calls=[]
    def handler(request):
        calls.append(request)
        assert request.url.path.endswith("/sendMessage")
        if status==0:
            raise httpx.ReadTimeout("fake timeout",request=request)
        return httpx.Response(status,json={"ok":status==200,"result":{"message_id":42},"parameters":{"retry_after":120}})
    with ConnectionPool(db[1],min_size=1,max_size=2) as pool:
        store(pool,owner,t,account,"telegram",ring,token)
        mid=send_message(pool,owner,t,account,chat,"hello","telegram-test")
        client=TelegramClient(httpx.MockTransport(handler))
        assert work_telegram_once(pool,service,t,ring,client)
        with psycopg.connect(db[0]) as conn:
            row=conn.execute("SELECT status,provider_message_id,attempts,next_attempt_at>now()+interval '110 seconds' FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()
            assert row[:3]==(expected,"42" if status==200 else None,1)
            if status==429:
                assert row[3]
        assert not work_telegram_once(pool,service,t,ring,client)
        assert len(calls)==1


@pytest.fixture
def telegram_case(db):
    from backend.credentials import Keyring,store
    t,account,chat,owner=uuid4(),uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'telegram edge')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','bot')",(t,account))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'12345')",(t,account,chat))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
    service=service_identity(db,t)
    ring=Keyring({1:secrets.token_bytes(32)},1)
    with ConnectionPool(db[1],min_size=1,max_size=4) as pool:
        store(pool,owner,t,account,"telegram",ring,("123:"+secrets.token_hex(16)).encode())
        yield pool,t,account,chat,owner,service,ring

def test_telegram_revoked_dispatch(db,telegram_case):
    import httpx
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    from backend.auth import send_proactive,send_message
    from backend.consent import grant,revoke
    pool,t,a,c,owner,service,ring=telegram_case
    cid=grant(pool,owner,t,a,"telegram","12345","marketing","written")
    mid=send_proactive(pool,owner,t,a,c,"hello","proactive","marketing")
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT proactive_scope FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()==("marketing",)
        assert conn.execute("SELECT account_id,provider,external_subject_id,scope,revoked_at FROM consent WHERE tenant_id=%s AND id=%s",(t,cid)).fetchone()==(a,"telegram","12345","marketing",None)
    assert revoke(pool,owner,t,a,"telegram","12345","marketing")
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(200,json={"ok":True,"result":{"message_id":42}})
    client=TelegramClient(httpx.MockTransport(handler))
    assert work_telegram_once(pool,service,t,ring,client)
    assert not calls
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,provider_message_id FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("failed",None)
        assert conn.execute("SELECT status FROM delivery_attempt WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchall()==[("failed",)]
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND target_id=%s AND action='queue.process'",(t,mid)).fetchone()[0]==2
    reactive=send_message(pool,owner,t,a,c,"reply","reactive")
    assert work_telegram_once(pool,service,t,ring,client)
    assert len(calls)==1
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reactive)).fetchone()==("accepted",)

def test_telegram_concurrent_and_fenced(db,telegram_case):
    import httpx
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    from backend.auth import send_message
    from backend.queue import finish
    from threading import Event
    pool,t,a,c,owner,service,ring=telegram_case
    mid=send_message(pool,owner,t,a,c,"hello","concurrent")
    entered,release=Event(),Event()
    calls=[]
    def handler(request):
        calls.append(request)
        entered.set()
        assert release.wait(10)
        return httpx.Response(200,json={"ok":True,"result":{"message_id":42}})
    client=TelegramClient(httpx.MockTransport(handler))
    with ThreadPoolExecutor(max_workers=2) as executor:
        first=executor.submit(work_telegram_once,pool,service,t,ring,client)
        try:
            assert entered.wait(10)
            with psycopg.connect(db[0]) as conn:
                token,attempt=conn.execute("SELECT lease_token,attempts FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()
            second=executor.submit(work_telegram_once,pool,service,t,ring,client)
            assert second.result(timeout=10) is False
        finally:
            release.set()
        assert first.result(timeout=10) is True
    assert len(calls)==1
    assert finish(pool,service,t,(mid,token,attempt),"accepted",provider_message_id="99") is False
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,provider_message_id FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("accepted","42")

def test_telegram_claim_filter(db,telegram_case):
    from backend.auth import send_message
    from backend.queue import claim
    pool,t,a,c,owner,service,ring=telegram_case
    other,chat=uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'max','other')",(t,other))
        conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'other')",(t,other,chat))
    mid=send_message(pool,owner,t,other,chat,"hello","other-provider")
    assert claim(pool,service,t,telegram_only=True) is None
    assert claim(pool,service,t) is None
    assert claim(pool,service,t,max_only=True)[0]==mid

def test_telegram_retry_exhaustion(db,telegram_case):
    import httpx
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    from backend.auth import send_message
    pool,t,a,c,owner,service,ring=telegram_case
    mid=send_message(pool,owner,t,a,c,"hello","retry")
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(503)
    client=TelegramClient(httpx.MockTransport(handler))
    for attempt in range(1,6):
        assert work_telegram_once(pool,service,t,ring,client)
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT status,attempts FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("pending" if attempt<5 else "failed",attempt)
            conn.execute("UPDATE outbox SET next_attempt_at=clock_timestamp() WHERE tenant_id=%s AND message_id=%s",(t,mid))
    assert not work_telegram_once(pool,service,t,ring,client)
    assert len(calls)==5
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status FROM delivery_attempt WHERE tenant_id=%s AND message_id=%s ORDER BY attempt",(t,mid)).fetchall()==[("retry",)]*4+[("failed",)]


def test_telegram_webhook_ingress(db):
    import hashlib
    from fastapi.testclient import TestClient
    from backend.main import create_app
    from backend.connectors.telegram_ingress import materialize_telegram
    from backend.queue import materialize
    t,a,installation=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'webhook')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','bot')",(t,a))
    user=service_identity(db,t)
    secret=secrets.token_urlsafe(32)
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO telegram_installation(opaque_id,tenant_id,account_id,service_user_id,secret_hash,bot_id) VALUES (%s,%s,%s,%s,%s,999)",(installation,t,a,user,hashlib.sha256(secret.encode()).digest()))
    payload={"update_id":123,"message":{"message_id":456,"from":{"id":789,"is_bot":False},"chat":{"id":-12345},"date":1700000000,"text":"hello"}}
    path=f"/v1/webhooks/telegram/{installation}"
    headers={"X-Telegram-Bot-Api-Secret-Token":secret}
    def counts():
        with psycopg.connect(db[0]) as conn:
            return tuple(conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(t,)).fetchone()[0] for table in ("inbox_event","conversation","message","outbox"))
    with ConnectionPool(db[1],min_size=1,max_size=4) as pool,TestClient(create_app(pool)) as client:
        assert client.post(path,json=payload).status_code==403
        assert client.post(f"/v1/webhooks/telegram/{uuid4()}",json=payload,headers=headers).status_code==404
        assert client.post(path,content=b"{",headers=headers).status_code==400
        assert client.post(path,content=b"x"*(1024*1024+1),headers=headers).status_code==413
        assert client.post(path,json={"update_id":1,"callback_query":{}},headers=headers).status_code==200
        assert client.post(path,json={"update_id":2,"message":{"photo":[]}},headers=headers).status_code==200
        for sender in ({"id":999},{"id":888,"is_bot":True}):
            bot={"update_id":3,"message":dict(payload["message"],**{"from":sender})}
            assert client.post(path,json=bot,headers=headers).status_code==200
        assert counts()==(0,0,0,0)
        assert client.post(path,json=payload,headers=headers).status_code==200
        assert counts()==(1,0,0,0)
        assert client.post(path,json=payload,headers=headers).json()["status"]=="duplicate"
        conflict=dict(payload,message=dict(payload["message"],text="changed"))
        assert client.post(path,json=conflict,headers=headers).status_code==409
        assert counts()==(1,0,0,0)
        with psycopg.connect(db[0]) as conn:
            event,stored=conn.execute("SELECT id,payload FROM inbox_event WHERE tenant_id=%s",(t,)).fetchone()
            assert stored==payload
        with pytest.raises(ValueError,match="provider ingress materializer"):
            materialize(pool,user,t,event,a,uuid4(),"hello")
        mid=materialize_telegram(pool,user,t,event)
        assert mid and materialize_telegram(pool,user,t,event) is None
        assert counts()==(1,1,1,0)
        second=dict(payload,update_id=124,message=dict(payload["message"],message_id=457))
        assert client.post(path,json=second,headers=headers).status_code==200
        with psycopg.connect(db[0]) as conn:
            event2=conn.execute("SELECT id FROM inbox_event WHERE tenant_id=%s AND event_key='124'",(t,)).fetchone()[0]
        assert materialize_telegram(pool,user,t,event2)
        assert counts()==(2,1,2,0)
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT direction,idempotency_key,body,inbound_provider_message_id,inbound_sender_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()==("inbound",str(event),"hello","456","789")
            assert conn.execute("SELECT external_chat_id FROM conversation WHERE tenant_id=%s",(t,)).fetchone()==("-12345",)
        with pool.connection() as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute("SELECT * FROM telegram_installation")


@pytest.fixture
def webhook_case(db):
    import hashlib
    from backend.main import create_app
    t,a,installation=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'webhook edge')",(t,))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','bot')",(t,a))
    user=service_identity(db,t)
    secret=secrets.token_urlsafe(32)
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO telegram_installation(opaque_id,tenant_id,account_id,service_user_id,secret_hash,bot_id) VALUES (%s,%s,%s,%s,%s,999)",(installation,t,a,user,hashlib.sha256(secret.encode()).digest()))
    payload={"update_id":123,"message":{"message_id":456,"from":{"id":789,"is_bot":False},"chat":{"id":-12345},"date":1700000000,"text":"hello"}}
    with ConnectionPool(db[1],min_size=1,max_size=4) as pool:
        yield pool,t,a,user,installation,secret,payload,create_app(pool)

def test_webhook_worker_discovery_rollback(db,webhook_case,monkeypatch):
    from fastapi.testclient import TestClient
    import backend.connectors.telegram_ingress as ingress
    pool,t,a,user,i,secret,payload,app=webhook_case
    with TestClient(app) as client:
        assert client.post(f"/v1/webhooks/telegram/{i}",json=payload,headers={"X-Telegram-Bot-Api-Secret-Token":secret}).status_code==200
    def fail(*args,**kwargs):
        raise RuntimeError("audit unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(ingress,"_append",fail)
        with pytest.raises(RuntimeError,match="audit unavailable"):
            ingress.process_pending_telegram(pool,user,t)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,attempts FROM inbox_event WHERE tenant_id=%s",(t,)).fetchall()==[("pending",0)]
        for table in ("conversation","message","outbox"):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(t,)).fetchone()[0]==0
    barrier=Barrier(2)
    def run():
        barrier.wait(timeout=10)
        return ingress.process_pending_telegram(pool,user,t)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures=[executor.submit(run) for _ in range(2)]
        results=[f.result(timeout=15) for f in futures]
    assert sum(x is not None for x in results)==1
    assert ingress.process_pending_telegram(pool,user,t) is None
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,attempts FROM inbox_event WHERE tenant_id=%s",(t,)).fetchall()==[("materialized",1)]
        for table,n in (("conversation",1),("message",1),("outbox",0)):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(t,)).fetchone()[0]==n

def test_webhook_concurrent_duplicate_and_materialize(db,webhook_case):
    from fastapi.testclient import TestClient
    from backend.connectors.telegram_ingress import materialize_telegram
    pool,t,a,user,i,secret,payload,app=webhook_case
    barrier=Barrier(2)
    def post():
        with TestClient(app) as client:
            barrier.wait(timeout=10)
            response=client.post(f"/v1/webhooks/telegram/{i}",json=payload,headers={"X-Telegram-Bot-Api-Secret-Token":secret})
            assert response.status_code==200
            return response.json()["status"]
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures=[executor.submit(post) for _ in range(2)]
        assert sorted(f.result(timeout=15) for f in futures)==["accepted","duplicate"]
    with psycopg.connect(db[0]) as conn:
        events=conn.execute("SELECT id FROM inbox_event WHERE tenant_id=%s",(t,)).fetchall()
        assert len(events)==1
    event=events[0][0]
    barrier=Barrier(2)
    def process():
        barrier.wait(timeout=10)
        return materialize_telegram(pool,user,t,event)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures=[executor.submit(process) for _ in range(2)]
        assert sum(f.result(timeout=15) is not None for f in futures)==1
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM message WHERE tenant_id=%s",(t,)).fetchone()[0]==1

@pytest.mark.parametrize("disabled",["installation","membership","user"])
def test_webhook_disabled_binding(db,webhook_case,disabled):
    from fastapi.testclient import TestClient
    pool,t,a,user,i,secret,payload,app=webhook_case
    with psycopg.connect(db[0]) as conn:
        if disabled=="installation":
            conn.execute("UPDATE telegram_installation SET active=false WHERE opaque_id=%s",(i,))
        elif disabled=="membership":
            conn.execute("UPDATE membership SET active=false WHERE tenant_id=%s AND user_id=%s",(t,user))
        else:
            conn.execute("UPDATE app_user SET active=false WHERE id=%s",(user,))
    with TestClient(app) as client:
        assert client.post(f"/v1/webhooks/telegram/{i}",json=payload,headers={"X-Telegram-Bot-Api-Secret-Token":secret}).status_code==404
    with psycopg.connect(db[0]) as conn:
        for table in ("inbox_event","conversation","message","outbox","audit_event"):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(t,)).fetchone()[0]==0

def test_webhook_tenant_spoof_and_secret_redaction(db,webhook_case,caplog):
    import logging
    from fastapi.testclient import TestClient
    from backend.connectors.telegram_ingress import materialize_telegram,process_pending_telegram
    from backend.auth import AccessDenied
    pool,t,a,user,i,secret,payload,app=webhook_case
    foreign=uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'foreign webhook')",(foreign,))
    foreign_user=service_identity(db,foreign)
    invalid=secrets.token_urlsafe(32)
    payload=dict(payload,tenant_id=str(foreign),account_id=str(uuid4()))
    headers={"X-Telegram-Bot-Api-Secret-Token":invalid,"X-Tenant-ID":str(foreign)}
    with caplog.at_level(logging.DEBUG),TestClient(app) as client:
        response=client.post(f"/v1/webhooks/telegram/{i}",json=payload,headers=headers)
        assert response.status_code==403
        assert invalid not in response.text and secret not in response.text
        with psycopg.connect(db[0]) as conn:
            for table in ("inbox_event","conversation","message","outbox","audit_event"):
                assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id IN (%s,%s)",(t,foreign)).fetchone()[0]==0
        headers["X-Telegram-Bot-Api-Secret-Token"]=secret
        assert client.post(f"/v1/webhooks/telegram/{i}",json=payload,headers=headers).status_code==200
    assert invalid not in caplog.text and secret not in caplog.text
    with psycopg.connect(db[0]) as conn:
        event,account=conn.execute("SELECT id,account_id FROM inbox_event WHERE tenant_id=%s",(t,)).fetchone()
        assert account==a
        assert conn.execute("SELECT count(*) FROM inbox_event WHERE tenant_id=%s",(foreign,)).fetchone()[0]==0
    with pytest.raises(AccessDenied):
        materialize_telegram(pool,foreign_user,t,event)
    assert materialize_telegram(pool,foreign_user,foreign,event) is None
    assert process_pending_telegram(pool,foreign_user,foreign) is None
    assert process_pending_telegram(pool,user,t)


def test_bitrix_install_refresh(db,caplog):
    import httpx,json,logging
    from fastapi.testclient import TestClient
    from backend.main import create_app
    from backend.connectors.bitrix import BitrixClient,refresh_if_needed,BitrixError
    from backend.credentials import Keyring
    t,foreign,owner=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'bitrix'),(%s,'foreign')",(t,foreign))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
    service=service_identity(db,t)
    outsider=service_identity(db,foreign)
    domain="example.bitrix24.ru"
    access,refresh,application,new_access,new_refresh=[secrets.token_urlsafe(32) for _ in range(5)]
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("app.info"):
            if access.encode() not in request.content:
                return httpx.Response(200,json={"error":"invalid_token"})
            return httpx.Response(200,json={"result":{"CODE":"app.test"}})
        return httpx.Response(200,json={"access_token":new_access,"refresh_token":new_refresh,"expires_in":3600,"member_id":"member-test","client_endpoint":"https://"+domain+"/rest/"})
    client=BitrixClient(domain,"app.test",secrets.token_urlsafe(32),httpx.MockTransport(handler),member_id="member-test")
    ring=Keyring({1:secrets.token_bytes(32)},1)
    auth={"domain":domain,"client_endpoint":"https://"+domain+"/rest/","server_endpoint":"https://oauth.bitrix.info/rest/","member_id":"member-test","access_token":access,"refresh_token":refresh,"application_token":application,"expires_in":"3600"}
    fields={"event":"ONAPPINSTALL","tenant_id":str(foreign),**{"auth["+k+"]":v for k,v in auth.items()}}
    with ConnectionPool(db[1],min_size=1,max_size=4) as pool,TestClient(create_app(bitrix_config=(pool,owner,t,ring,client))) as web,caplog.at_level(logging.DEBUG):
        assert web.post("/bitrix/install",data=fields).status_code==200
        assert web.post("/bitrix/install",data=fields).status_code==200
        assert web.post("/bitrix/install",data=dict(fields,**{"auth[access_token]":"invalid"})).status_code==403
        with psycopg.connect(db[0]) as conn:
            rows=conn.execute("SELECT id,tenant_id,key_version,nonce,ciphertext FROM bitrix_installation WHERE domain=%s",(domain,)).fetchall()
            assert len(rows)==1 and rows[0][1]==t
            i=rows[0][0]
            assert access.encode() not in rows[0][4] and refresh.encode() not in rows[0][4]
        assert not refresh_if_needed(pool,service,t,i,ring,client)
        with psycopg.connect(db[0]) as conn:
            conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
        assert refresh_if_needed(pool,service,t,i,ring,client)
        assert not refresh_if_needed(pool,service,t,i,ring,client)
        assert calls.count("/oauth/token/")==1
        with pytest.raises(BitrixError):
            refresh_if_needed(pool,outsider,foreign,i,ring,client)
        with tenant_transaction(pool,foreign) as conn:
            assert conn.execute("SELECT * FROM bitrix_installation").fetchall()==[]
        with psycopg.connect(db[0]) as conn:
            row=conn.execute("SELECT key_version,nonce,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s",(t,i)).fetchone()
            assert json.loads(ring.decrypt(t,i,"bitrix24",*row))=={"access_token":new_access,"refresh_token":new_refresh,"application_token":application}
    for secret in (access,refresh,application,new_access,new_refresh):
        assert secret not in caplog.text and secret not in repr(client)


@pytest.fixture
def bitrix_case(db):
    import httpx
    from backend.connectors.bitrix import BitrixClient,install
    from backend.credentials import Keyring
    t,foreign,owner=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'bitrix edge'),(%s,'foreign edge')",(t,foreign))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
    service=service_identity(db,t)
    suffix=uuid4().hex
    domain=f"edge-{suffix}.bitrix24.ru"
    member=f"edge-{suffix}"
    code=f"app.edge.{suffix}"
    auth={"domain":domain,"client_endpoint":"https://"+domain+"/rest/","server_endpoint":"https://oauth.bitrix.info/rest/","member_id":member,"access_token":secrets.token_urlsafe(32),"refresh_token":secrets.token_urlsafe(32),"application_token":secrets.token_urlsafe(32),"expires_in":"3600"}
    ring=Keyring({1:secrets.token_bytes(32)},1)
    def make(handler):
        return BitrixClient(domain,code,secrets.token_urlsafe(32),httpx.MockTransport(handler),member_id=member)
    def verify(request):
        return httpx.Response(200,json={"result":{"CODE":code}})
    with ConnectionPool(db[1],min_size=1,max_size=4) as pool:
        yield pool,t,foreign,owner,service,ring,auth,make,verify

def test_bitrix_callback_validation(db,bitrix_case):
    import httpx
    from fastapi.testclient import TestClient
    from backend.main import create_app
    pool,t,foreign,owner,service,ring,auth,make,verify=bitrix_case
    fields={"event":"ONAPPINSTALL",**{"auth["+k+"]":v for k,v in auth.items()}}
    with TestClient(create_app(bitrix_config=(pool,owner,t,ring,make(verify)))) as web:
        for key,value in (("domain","wrong.bitrix24.ru"),("client_endpoint","https://wrong.invalid/rest/"),("server_endpoint","https://wrong.invalid/"),("member_id","foreign-member"),("extra","unexpected")):
            assert web.post("/bitrix/install",data=dict(fields,**{"auth["+key+"]":value})).status_code==403
        missing=dict(fields)
        del missing["auth[refresh_token]"]
        assert web.post("/bitrix/install",data=missing).status_code==403
        assert web.post("/bitrix/install",data=dict(fields,event="OTHER")).status_code==403
        assert web.post("/bitrix/install",content="event=ONAPPINSTALL&event=ONAPPINSTALL",headers={"content-type":"application/x-www-form-urlencoded"}).status_code==403
        assert web.post("/bitrix/install",json=fields).status_code==400
        assert web.post("/bitrix/install",content=b"x"*65537,headers={"content-type":"application/x-www-form-urlencoded"}).status_code==413
    wrong=make(lambda request:httpx.Response(200,json={"result":{"CODE":"wrong"}}))
    with TestClient(create_app(bitrix_config=(pool,owner,t,ring,wrong))) as web:
        assert web.post("/bitrix/install",data=fields).status_code==403
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM bitrix_installation WHERE tenant_id=%s",(t,)).fetchone()[0]==0

def test_bitrix_refresh_fencing(db,bitrix_case):
    import httpx
    from threading import Event
    from backend.connectors.bitrix import install,refresh_if_needed
    pool,t,foreign,owner,service,ring,auth,make,verify=bitrix_case
    i=install(pool,owner,t,ring,make(verify),auth)
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
    entered,release=Event(),Event()
    calls=[]
    def handler(request):
        calls.append(request)
        entered.set()
        assert release.wait(10)
        return httpx.Response(200,json=dict(auth,access_token="new-access",refresh_token="new-refresh"))
    client=make(handler)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first=executor.submit(refresh_if_needed,pool,service,t,i,ring,client)
        try:
            assert entered.wait(10)
            second=executor.submit(refresh_if_needed,pool,service,t,i,ring,client)
            assert second.result(timeout=5) is False
            # Reinstall commits while HTTP is blocked, invalidating the old reservation.
            fresh=dict(auth,access_token="reinstalled-access",refresh_token="reinstalled-refresh")
            assert install(pool,owner,t,ring,make(verify),fresh)==i
        finally:
            release.set()
        assert first.result(timeout=10) is False
    assert len(calls)==1
    with psycopg.connect(db[0]) as conn:
        row=conn.execute("SELECT status,refresh_reservation,key_version,nonce,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s",(t,i)).fetchone()
        assert row[:2]==("active",None)
        assert b"reinstalled-refresh" in ring.decrypt(t,i,"bitrix24",*row[2:])

@pytest.mark.parametrize("error",["invalid_grant","timeout"])
def test_bitrix_refresh_failure(db,bitrix_case,error):
    import httpx
    from backend.connectors.bitrix import install,refresh_if_needed,BitrixError
    pool,t,foreign,owner,service,ring,auth,make,verify=bitrix_case
    i=install(pool,owner,t,ring,make(verify),auth)
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
        before=conn.execute("SELECT ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s",(t,i)).fetchone()
    calls=[]
    def handler(request):
        calls.append(request)
        if error=="timeout":
            raise httpx.ReadTimeout("fake")
        return httpx.Response(400,json={"error":"invalid_grant"})
    client=make(handler)
    with pytest.raises(BitrixError):
        refresh_if_needed(pool,service,t,i,ring,client)
    with pytest.raises(BitrixError):
        refresh_if_needed(pool,service,t,i,ring,client)
    assert len(calls)==1
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,refresh_reservation,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s",(t,i)).fetchone()==("reauthorize",None,before[0])

def test_bitrix_rls_write(db,bitrix_case):
    from backend.connectors.bitrix import install
    pool,t,foreign,owner,service,ring,auth,make,verify=bitrix_case
    i=install(pool,owner,t,ring,make(verify),auth)
    with pool.connection() as conn:
        assert conn.execute("SELECT * FROM bitrix_installation").fetchall()==[]
        assert conn.execute("UPDATE bitrix_installation SET status='reauthorize'").rowcount==0
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s",(t,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_installation(tenant_id,id,domain,member_id,status,client_id,expires_at,key_version,nonce,ciphertext) VALUES (%s,%s,'other','other','active','app',now(),1,%s,%s)",(t,uuid4(),bytes(12),bytes(16)))
    with tenant_transaction(pool,t) as conn:
        for sql in ("DELETE FROM bitrix_installation","TRUNCATE bitrix_installation"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute(sql)
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("UPDATE bitrix_installation SET tenant_id=%s WHERE id=%s",(foreign,i))

def test_bitrix_exchange_mock():
    import httpx
    from urllib.parse import parse_qs
    from backend.connectors.bitrix import BitrixClient
    def handler(request):
        assert request.url.host=="oauth.bitrix.info"
        assert parse_qs(request.content.decode())["grant_type"]==["authorization_code"]
        assert parse_qs(request.content.decode())["code"]==["fake-code"]
        return httpx.Response(200,json={"access_token":"fake-access"})
    client=BitrixClient("edge.bitrix24.ru","app.edge","fake-secret",httpx.MockTransport(handler),member_id="edge-member")
    assert client.exchange("fake-code")=={"access_token":"fake-access"}


def test_bitrix_open_lines(db,bitrix_case,caplog):
    import httpx,json,logging
    from backend.connectors.bitrix import install,BitrixError
    from backend.connectors.bitrix_lines import bind_line,configure_line,list_lines
    from backend.auth import AccessDenied
    pool,t,foreign,owner,service,ring,auth,make,verify=bitrix_case
    i=install(pool,owner,t,ring,make(verify),auth)
    account=uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','line-bot')",(t,account))
    binding=bind_line(pool,owner,t,i,12,account)
    assert bind_line(pool,owner,t,i,12,account)==binding
    with pytest.raises(BitrixError):
        bind_line(pool,owner,t,i,13,account)
    calls=[]
    connector="pro_gateway_"+account.hex
    def handler(request):
        method=request.url.path.split("/")[-1]
        data=json.loads(request.content)
        assert data["auth"]==auth["access_token"]
        calls.append(method)
        if method=="imopenlines.config.list.get":
            result=[{"ID":"12"}]
        elif method=="imconnector.register":
            assert data["ID"]==connector
            result={"result":True}
        elif method=="imconnector.status":
            result={"LINE":12,"CONNECTOR":connector,"STATUS":True,"CONFIGURED":True,"ERROR":False}
        else:
            assert data["LINE"]==12 and data["CONNECTOR"]==connector
            result=True
        return httpx.Response(200,json={"result":result})
    client=make(handler)
    args=(pool,owner,service,t,binding,ring,client,"https://gateway.example/settings",{"DATA_IMAGE":"data:image/svg+xml,%3Csvg%2F%3E"})
    with caplog.at_level(logging.DEBUG):
        assert list_lines(pool,owner,service,t,i,ring,client)==[{"ID":"12"}]
        assert configure_line(*args)
        assert configure_line(*args)
    assert auth["access_token"] not in caplog.text
    assert calls.count("imconnector.activate")==2
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT active FROM bitrix_line WHERE tenant_id=%s AND id=%s",(t,binding)).fetchone()==(True,)
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_line").fetchall()==[]
        assert conn.execute("UPDATE bitrix_line SET active=false").rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_line(tenant_id,id,installation_id,line_id,connector_id,account_id) VALUES (%s,%s,%s,13,'other',%s)",(t,uuid4(),i,account))
    with pytest.raises(AccessDenied):
        configure_line(pool,service,service,t,binding,ring,client,args[-2],args[-1])
    denied=make(lambda request:httpx.Response(403,json={"error":"insufficient_scope","error_description":auth["access_token"]}))
    with pytest.raises(BitrixError,match="Bitrix REST failed"):
        configure_line(*args[:6],denied,*args[7:])
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT active FROM bitrix_line WHERE tenant_id=%s AND id=%s",(t,binding)).fetchone()==(False,)
        conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s AND id=%s",(t,i))
    before=len(calls)
    with pytest.raises(BitrixError):
        configure_line(*args)
    assert len(calls)==before


@pytest.fixture
def line_case(db,bitrix_case):
    from backend.connectors.bitrix import install
    from backend.connectors.bitrix_lines import bind_line
    pool,t,foreign,owner,service,ring,auth,make,verify=bitrix_case
    i=install(pool,owner,t,ring,make(verify),auth)
    account=uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','line-bot')",(t,account))
    binding=bind_line(pool,owner,t,i,12,account)
    return pool,t,foreign,owner,service,ring,auth,make,i,account,binding

def _line_response(request,account):
    import httpx,json
    method=request.url.path.split("/")[-1]
    if method=="imopenlines.config.list.get":
        result=[{"ID":"12"}]
    elif method=="imconnector.register":
        result={"result":True}
    elif method=="imconnector.status":
        result={"LINE":12,"CONNECTOR":"pro_gateway_"+account.hex,"STATUS":True,"CONFIGURED":True,"ERROR":False}
    else:
        result=True
    return httpx.Response(200,json={"result":result})

def _configure_case(case,client):
    from backend.connectors.bitrix_lines import configure_line
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    return configure_line(pool,owner,service,t,binding,ring,client,"https://gateway.example/settings",{})

def test_open_lines_refresh_rest(db,line_case,caplog):
    import httpx,json,logging
    from backend.connectors.bitrix import BitrixError
    from backend.connectors.bitrix_lines import list_lines
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    new=secrets.token_urlsafe(32)
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        if request.url.path=="/oauth/token/":
            return httpx.Response(200,json=dict(auth,access_token=new,refresh_token="new-refresh"))
        assert json.loads(request.content)["auth"]==new
        return _line_response(request,account)
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
    client=make(handler)
    with caplog.at_level(logging.DEBUG):
        assert list_lines(pool,owner,service,t,i,ring,client)==[{"ID":"12"}]
        assert list_lines(pool,owner,service,t,i,ring,client)==[{"ID":"12"}]
    assert calls.count("/oauth/token/")==1 and len(calls)==3
    assert new not in caplog.text and auth["access_token"] not in caplog.text
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
    failed=[]
    def fail(request):
        failed.append(request.url.path)
        return httpx.Response(400,json={"error":"invalid_grant"})
    for _ in range(2):
        with pytest.raises(BitrixError):
            list_lines(pool,owner,service,t,i,ring,make(fail))
    assert failed==["/oauth/token/"]

@pytest.mark.parametrize("stage",["imopenlines.config.list.get","imconnector.register","imconnector.activate","imconnector.connector.data.set","imconnector.status"])
@pytest.mark.parametrize("failure",["denied","exception","malformed"])
def test_open_lines_stage_failure(db,line_case,stage,failure):
    import httpx
    from backend.connectors.bitrix import BitrixError
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    good=make(lambda request:_line_response(request,account))
    assert _configure_case(line_case,good)
    calls=[]
    def handler(request):
        method=request.url.path.split("/")[-1]
        calls.append(method)
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT active FROM bitrix_line WHERE tenant_id=%s AND id=%s",(t,binding)).fetchone()==(False,)
        if method==stage:
            if failure=="exception":
                raise httpx.ReadTimeout("mock failure")
            if failure=="denied":
                return httpx.Response(403,json={"error":"denied"})
            return httpx.Response(200,json={"result":None})
        return _line_response(request,account)
    with pytest.raises(BitrixError):
        _configure_case(line_case,make(handler))
    assert calls[-1]==stage
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT active,provisioning_reservation FROM bitrix_line WHERE tenant_id=%s AND id=%s",(t,binding)).fetchone()==(False,None)
    assert _configure_case(line_case,good)

@pytest.mark.parametrize("change",["nonce","disabled","binding","revoked"])
def test_open_lines_fencing(db,line_case,change):
    from threading import Event
    from backend.connectors.bitrix import BitrixError
    from backend.connectors.bitrix_lines import set_binding_enabled
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    entered,release=Event(),Event()
    def handler(request):
        if request.url.path.endswith("imconnector.status"):
            entered.set()
            assert release.wait(10)
        return _line_response(request,account)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first=executor.submit(_configure_case,line_case,make(handler))
        try:
            assert entered.wait(10)
            second=executor.submit(_configure_case,line_case,make(lambda request:pytest.fail("concurrent HTTP")))
            with pytest.raises(BitrixError):
                second.result(timeout=5)
            if change=="disabled":
                set_binding_enabled(pool,owner,t,binding,False)
            else:
                with psycopg.connect(db[0]) as conn:
                    if change=="nonce":
                        conn.execute("UPDATE bitrix_installation SET nonce=%s WHERE tenant_id=%s AND id=%s",(secrets.token_bytes(12),t,i))
                    elif change=="revoked":
                        conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s AND id=%s",(t,i))
                    else:
                        conn.execute("UPDATE bitrix_line SET line_id=13 WHERE tenant_id=%s AND id=%s",(t,binding))
        finally:
            release.set()
        with pytest.raises(BitrixError,match="binding changed"):
            first.result(timeout=10)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT active,provisioning_reservation FROM bitrix_line WHERE tenant_id=%s AND id=%s",(t,binding)).fetchone()==(False,None)
    if change=="disabled":
        with pytest.raises(BitrixError):
            _configure_case(line_case,make(lambda request:pytest.fail("disabled HTTP")))

def test_open_lines_pagination(db,line_case):
    import httpx,json
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    offsets=[]
    def handler(request):
        if request.url.path.endswith("imopenlines.config.list.get"):
            params=json.loads(request.content)["PARAMS"]
            offsets.append(params["offset"])
            assert params["limit"]==50
            return httpx.Response(200,json={"result":[{"ID":str(x)} for x in range(100,150)] if params["offset"]==0 else [{"ID":"12"}]})
        return _line_response(request,account)
    assert _configure_case(line_case,make(handler))
    assert offsets==[0,50]

def test_open_lines_rls_fk(db,line_case):
    from backend.connectors.bitrix import install,BitrixError
    from backend.connectors.bitrix_lines import bind_line
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    other_account=uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','foreign-bot')",(foreign,other_account))
    with pool.connection() as conn:
        assert conn.execute("SELECT * FROM bitrix_line").fetchall()==[]
        assert conn.execute("UPDATE bitrix_line SET active=false").rowcount==0
    with tenant_transaction(pool,t) as conn:
        with pytest.raises(psycopg.errors.ForeignKeyViolation),conn.transaction():
            conn.execute("INSERT INTO bitrix_line(tenant_id,id,installation_id,line_id,connector_id,account_id) VALUES (%s,%s,%s,13,'foreign_account',%s)",(t,uuid4(),i,other_account))
        for sql in ("DELETE FROM bitrix_line","TRUNCATE bitrix_line"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute(sql)
    with tenant_transaction(pool,foreign) as conn:
        with pytest.raises(psycopg.errors.ForeignKeyViolation),conn.transaction():
            conn.execute("INSERT INTO bitrix_line(tenant_id,id,installation_id,line_id,connector_id,account_id) VALUES (%s,%s,%s,13,'foreign_installation',%s)",(foreign,uuid4(),i,other_account))


def test_bitrix_delivery_queue(db,line_case):
    from backend.connectors.bitrix_delivery import claim,finish
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    mid,conv=uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'123')",(t,account,conv))
        conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body,inbound_provider_message_id,inbound_sender_id,inbound_sent_at)
            VALUES (%s,%s,%s,%s,'inbound','queue-test','hello','456','789',now())""",(t,account,conv,mid))
        for _ in range(2):
            conn.execute("INSERT INTO bitrix_delivery(tenant_id,message_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",(t,mid))
    assert claim(pool,service,t,i) is None
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,attempts FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("blocked",0)
        conn.execute("UPDATE bitrix_line SET active=true WHERE tenant_id=%s AND id=%s",(t,binding))
    row,lease=claim(pool,service,t,i)
    assert row[0]==mid and row[1]==binding
    assert claim(pool,service,t,i) is None
    assert not finish(pool,service,t,mid,uuid4(),"accepted")
    assert finish(pool,service,t,mid,lease,"retry",10)
    assert claim(pool,service,t,i) is None
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_delivery SET next_attempt_at=now()-interval '1 second' WHERE tenant_id=%s AND message_id=%s",(t,mid))
    row,second=claim(pool,service,t,i)
    assert not finish(pool,service,t,mid,lease,"accepted")
    assert finish(pool,service,t,mid,second,"accepted")
    assert claim(pool,service,t,i) is None
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_delivery").fetchall()==[]


@pytest.fixture
def delivery_case(db,line_case):
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    mid,conv=uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'123')",(t,account,conv))
        conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body,inbound_provider_message_id,inbound_sender_id,inbound_sent_at)
            VALUES (%s,%s,%s,%s,'inbound','delivery-test','hello','456','789',to_timestamp(1700000000))""",(t,account,conv,mid))
        conn.execute("INSERT INTO bitrix_delivery(tenant_id,message_id) VALUES (%s,%s)",(t,mid))
        conn.execute("UPDATE bitrix_line SET active=true WHERE tenant_id=%s AND id=%s",(t,binding))
    return line_case,mid

def _delivery_success(payload):
    import httpx
    item=payload["MESSAGES"][0]
    return httpx.Response(200,json={"result":{"SUCCESS":True,"DATA":{"RESULT":[{"SUCCESS":True,"message":{"id":item["message"]["id"]},"chat":{"id":item["chat"]["id"]},"session":{"ID":"1","CHAT_ID":"2"}}]}}})

@pytest.mark.parametrize("kind,expected",[("success","accepted"),("429","pending"),("503","pending"),("403","failed"),("timeout","uncertain"),("malformed","uncertain"),("wrong_id","uncertain")])
def test_bitrix_delivery_http(db,delivery_case,kind,expected,caplog):
    import httpx,json,logging
    from backend.connectors.bitrix_delivery import work_once
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    calls=[]
    def handler(request):
        calls.append(request)
        payload=json.loads(request.content)
        assert payload=={"auth":auth["access_token"],"CONNECTOR":"pro_gateway_"+account.hex,"LINE":12,"MESSAGES":[{"user":{"id":"789"},"chat":{"id":"123"},"message":{"id":str(mid),"date":1700000000,"text":"hello","disable_crm":"Y"}}]}
        if kind=="timeout":
            raise httpx.ReadTimeout(auth["access_token"])
        if kind=="malformed":
            return httpx.Response(200,json={"result":True})
        if kind=="wrong_id":
            payload["MESSAGES"][0]["message"]["id"]="wrong"
        if kind in ("success","wrong_id"):
            return _delivery_success(payload)
        return httpx.Response(int(kind),headers={"Retry-After":"30"},json={"error":auth["access_token"]})
    client=make(handler)
    with caplog.at_level(logging.DEBUG):
        assert work_once(pool,service,t,i,ring,client)
        assert not work_once(pool,service,t,i,ring,client)
    assert len(calls)==1 and auth["access_token"] not in caplog.text
    with psycopg.connect(db[0]) as conn:
        status,attempts,delay=conn.execute("SELECT status,attempts,extract(epoch from next_attempt_at-now()) FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()
        assert (status,attempts)==(expected,1)
        if expected=="pending":
            assert 25<delay<=30

@pytest.mark.parametrize("change",["nonce","revoked","disabled","lease","line"])
def test_bitrix_delivery_inflight_fence(db,delivery_case,change):
    import json
    from threading import Event
    from backend.connectors.bitrix_delivery import work_once,claim
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    entered,release=Event(),Event()
    def handler(request):
        entered.set()
        assert release.wait(10)
        return _delivery_success(json.loads(request.content))
    with ThreadPoolExecutor(max_workers=2) as executor:
        first=executor.submit(work_once,pool,service,t,i,ring,make(handler))
        try:
            assert entered.wait(10)
            assert executor.submit(work_once,pool,service,t,i,ring,make(lambda request:pytest.fail("duplicate HTTP"))).result(timeout=5) is False
            with psycopg.connect(db[0]) as conn:
                if change=="nonce":
                    conn.execute("UPDATE bitrix_installation SET nonce=%s WHERE tenant_id=%s AND id=%s",(secrets.token_bytes(12),t,i))
                elif change=="revoked":
                    conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s AND id=%s",(t,i))
                elif change=="disabled":
                    conn.execute("UPDATE bitrix_line SET enabled=false,active=false WHERE tenant_id=%s AND id=%s",(t,binding))
                elif change=="line":
                    conn.execute("UPDATE bitrix_line SET line_id=13 WHERE tenant_id=%s AND id=%s",(t,binding))
                else:
                    conn.execute("UPDATE bitrix_delivery SET lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s AND message_id=%s",(t,mid))
        finally:
            release.set()
        assert first.result(timeout=10)
    if change=="lease":
        assert claim(pool,service,t,i) is None
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("uncertain",)

def test_bitrix_delivery_refresh(db,delivery_case):
    import httpx,json
    from backend.connectors.bitrix_delivery import work_once
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        if request.url.path=="/oauth/token/":
            return httpx.Response(200,json=dict(auth,access_token="new-access",refresh_token="new-refresh"))
        payload=json.loads(request.content)
        assert payload["auth"]=="new-access"
        return _delivery_success(payload)
    assert work_once(pool,service,t,i,ring,make(handler))
    assert calls==["/oauth/token/","/rest/imconnector.send.messages"]
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("accepted",)

def test_bitrix_expiry_installation_scope(db,delivery_case):
    from backend.connectors.bitrix_delivery import claim
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    other_i,other_b,other_mid,other_conv,other_account=[uuid4() for _ in range(5)]
    with psycopg.connect(db[0]) as conn:
        conn.execute("""INSERT INTO bitrix_installation(tenant_id,id,domain,member_id,status,client_id,expires_at,key_version,nonce,ciphertext)
            SELECT tenant_id,%s,%s,%s,status,client_id,expires_at,key_version,nonce,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s""",(other_i,str(other_i)+".bitrix24.ru",str(other_i),t,i))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','other-bot')",(t,other_account))
        conn.execute("INSERT INTO bitrix_line(tenant_id,id,installation_id,line_id,connector_id,account_id,active) VALUES (%s,%s,%s,13,'other',%s,true)",(t,other_b,other_i,other_account))
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'123')",(t,other_account,other_conv))
        conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound','other','hello')",(t,other_account,other_conv,other_mid))
        conn.execute("INSERT INTO bitrix_delivery(tenant_id,message_id) VALUES (%s,%s)",(t,other_mid))
        for m,b in ((mid,binding),(other_mid,other_b)):
            conn.execute("UPDATE bitrix_delivery SET binding_id=%s,status='processing',attempts=1,lease_token=%s,lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s AND message_id=%s",(b,uuid4(),t,m))
    assert claim(pool,service,t,i) is None
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("uncertain",)
        assert conn.execute("SELECT status FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,other_mid)).fetchone()==("processing",)
    assert claim(pool,service,t,other_i) is None


def test_bitrix_materialize_enqueue(db,line_case):
    from backend.queue import receive
    from backend.connectors.telegram_ingress import materialize_telegram
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    payload={"update_id":123,"message":{"message_id":456,"from":{"id":789},"chat":{"id":123},"date":1700000000,"text":"hello"}}
    event,created=receive(pool,service,t,account,"telegram","123",payload,telegram_webhook=True)
    assert created
    mid=materialize_telegram(pool,service,t,event)
    assert mid is not None
    assert materialize_telegram(pool,service,t,event) is None
    with psycopg.connect(db[0]) as conn:
        for _ in range(2):
            conn.execute("""INSERT INTO bitrix_delivery(tenant_id,message_id)
                SELECT m.tenant_id,m.id FROM message m JOIN channel_account a ON a.tenant_id=m.tenant_id AND a.id=m.account_id
                WHERE m.tenant_id=%s AND a.provider='telegram' AND m.direction='inbound' AND m.inbound_provider_message_id IS NOT NULL AND m.inbound_sender_id IS NOT NULL AND m.inbound_sent_at IS NOT NULL
                ON CONFLICT (tenant_id,message_id) DO NOTHING""",(t,))
        assert conn.execute("SELECT message_id,status FROM bitrix_delivery WHERE tenant_id=%s",(t,)).fetchall()==[(mid,"blocked")]
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()[0]==0


def test_bitrix_delivery_rls_grants(db,delivery_case):
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with pool.connection() as conn:
        assert conn.execute("SELECT * FROM bitrix_delivery").fetchall()==[]
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_delivery").fetchall()==[]
        assert conn.execute("UPDATE bitrix_delivery SET attempts=1 WHERE tenant_id=%s AND message_id=%s",(t,mid)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_delivery(tenant_id,message_id) VALUES (%s,%s)",(t,mid))
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("UPDATE bitrix_delivery SET attempts=1 WHERE tenant_id=%s AND message_id=%s",(t,mid)).rowcount==1
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("UPDATE bitrix_delivery SET tenant_id=%s WHERE message_id=%s",(foreign,mid))
        for statement in ("DELETE FROM bitrix_delivery","TRUNCATE bitrix_delivery"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute(statement)

@pytest.mark.parametrize("change",["nonce","status","binding"])
def test_bitrix_delivery_preflight(db,delivery_case,monkeypatch,change):
    import backend.connectors.bitrix_lines as lines
    from backend.connectors.bitrix_delivery import work_once
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    original=lines._token
    def changed(*args):
        token,nonce=original(*args)
        with psycopg.connect(db[0]) as conn:
            if change=="nonce":
                conn.execute("UPDATE bitrix_installation SET nonce=%s WHERE tenant_id=%s AND id=%s",(secrets.token_bytes(12),t,i))
            elif change=="status":
                conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s AND id=%s",(t,i))
            else:
                conn.execute("UPDATE bitrix_line SET enabled=false,active=false WHERE tenant_id=%s AND id=%s",(t,binding))
        return token,nonce
    monkeypatch.setattr(lines,"_token",changed)
    assert work_once(pool,service,t,i,ring,make(lambda request:pytest.fail("unexpected HTTP")))
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,attempts,lease_token,lease_expires_at FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("pending",1,None,None)

def test_bitrix_delivery_refresh_denied(db,delivery_case):
    import httpx
    from backend.connectors.bitrix_delivery import work_once
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_installation SET expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,i))
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(400,json={"error":"invalid_grant"})
    assert work_once(pool,service,t,i,ring,make(handler))
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,lease_token,lease_expires_at FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("pending",None,None)
        assert conn.execute("SELECT status FROM bitrix_installation WHERE tenant_id=%s AND id=%s",(t,i)).fetchone()==("reauthorize",)
        conn.execute("UPDATE bitrix_delivery SET next_attempt_at=now() WHERE tenant_id=%s AND message_id=%s",(t,mid))
    assert not work_once(pool,service,t,i,ring,make(handler))
    assert calls==["/oauth/token/"]

def test_bitrix_delivery_max_attempts(db,delivery_case):
    import httpx
    from backend.connectors.bitrix_delivery import work_once
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(503)
    client=make(handler)
    for n in range(1,6):
        assert work_once(pool,service,t,i,ring,client)
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT status,attempts,lease_token FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("pending" if n<5 else "failed",n,None)
            conn.execute("UPDATE bitrix_delivery SET next_attempt_at=now() WHERE tenant_id=%s AND message_id=%s",(t,mid))
    assert not work_once(pool,service,t,i,ring,client)
    assert len(calls)==5

def test_bitrix_delivery_expired_finish(db,delivery_case):
    from backend.connectors.bitrix_delivery import claim,finish
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    row,lease=claim(pool,service,t,i)
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_delivery SET lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s AND message_id=%s",(t,mid))
    assert finish(pool,service,t,mid,lease,"accepted") is False
    assert claim(pool,service,t,i) is None
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,lease_token FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,mid)).fetchone()==("uncertain",None)

def test_bitrix_enqueue_rollback(db,line_case,monkeypatch):
    from backend.queue import receive
    import backend.connectors.telegram_ingress as ingress
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=line_case
    payload={"update_id":123,"message":{"message_id":456,"from":{"id":789},"chat":{"id":123},"date":1700000000,"text":"hello"}}
    event,_=receive(pool,service,t,account,"telegram","123",payload,telegram_webhook=True)
    def fail(*args,**kwargs):
        raise RuntimeError("injected audit failure")
    with monkeypatch.context() as patch:
        patch.setattr(ingress,"_append",fail)
        with pytest.raises(RuntimeError,match="injected audit failure"):
            ingress.materialize_telegram(pool,service,t,event)
    with tenant_transaction(pool,t) as conn:
        for table in ("conversation","message","outbox","bitrix_delivery"):
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==0
        assert conn.execute("SELECT status,attempts FROM inbox_event WHERE id=%s",(event,)).fetchone()==("pending",0)
    mid=ingress.materialize_telegram(pool,service,t,event)
    assert mid is not None
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT message_id,status FROM bitrix_delivery").fetchall()==[(mid,"blocked")]

def test_bitrix_upgrade_backfill(tmp_path):
    import shutil
    name="gateway_upgrade_"+uuid4().hex
    with psycopg.connect(DSN,autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            dsn=make_conninfo(DSN,dbname=name)
            for path in sorted(Path("migrations").glob("[0-9]*.sql")):
                if path.name.startswith("010_"):
                    migration=path
                elif int(path.name.split("_")[0])<10:
                    shutil.copyfile(path,tmp_path/path.name)
            assert migrate(dsn,tmp_path)==9
            t,account,conv,mid,other=[uuid4() for _ in range(5)]
            with psycopg.connect(dsn) as conn:
                conn.execute("INSERT INTO tenant VALUES (%s,'upgrade')",(t,))
                conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','upgrade')",(t,account))
                conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'123')",(t,account,conv))
                for m,direction in ((mid,"inbound"),(other,"outbound")):
                    conn.execute("""INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body,inbound_provider_message_id,inbound_sender_id,inbound_sent_at)
                        VALUES (%s,%s,%s,%s,%s,%s,'hello','456','789',now())""",(t,account,conv,m,direction,str(m)))
            shutil.copyfile(migration,tmp_path/migration.name)
            assert migrate(dsn,tmp_path)==1
            assert migrate(dsn,tmp_path)==0
            with psycopg.connect(dsn) as conn:
                backfill=migration.read_text().split("INSERT INTO bitrix_delivery(tenant_id,message_id)",1)[1]
                conn.execute("INSERT INTO bitrix_delivery(tenant_id,message_id)"+backfill)
                assert conn.execute("SELECT message_id,status,attempts FROM bitrix_delivery").fetchall()==[(mid,"blocked",0)]
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_bitrix_reply_ingress(db,delivery_case,monkeypatch):
    import httpx,json
    from urllib.parse import urlencode
    from fastapi.testclient import TestClient
    from backend.main import create_app
    import backend.connectors.bitrix_replies as replies
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    url="https://gateway.example/bitrix/handler"
    registered=[]
    calls=[]
    def handler(request):
        method=request.url.path.split("/")[-1]
        calls.append(method)
        if method=="event.bind":
            data=json.loads(request.content)
            assert data["event"]==replies.EVENT and data["handler"]==url
            registered.append({"event":replies.EVENT,"handler":url,"offline":0})
            result=True
        else:
            assert method=="event.get"
            result=registered
        return httpx.Response(200,json={"result":result})
    client=make(handler)
    assert replies.subscribe(pool,owner,service,t,i,ring,client,url)
    assert replies.subscribe(pool,owner,service,t,i,ring,client,url)
    assert calls.count("event.bind")==1
    app=create_app(bitrix_reply_config=(pool,service,t,i,ring,client,url))
    fields={"event":replies.EVENT,"event_handler_id":"1","ts":"1700000000","data[CONNECTOR]":"pro_gateway_"+account.hex,"data[LINE]":"12"}
    fields.update({"auth["+k+"]":auth[k] for k in ("domain","member_id","application_token","client_endpoint","server_endpoint")})
    prefix="data[MESSAGES][0]"
    fields.update({prefix+"[im][chat_id]":"10",prefix+"[im][message_id]":"20",prefix+"[message][user_id]":"30",prefix+"[message][text]":"reply",prefix+"[chat][id]":"123"})
    def post(data):
        with TestClient(app) as tc:
            return tc.post("/bitrix/handler",content=urlencode(data),headers={"content-type":"application/x-www-form-urlencoded"}).status_code
    for key,value in (("auth[application_token]","wrong"),("auth[domain]","wrong"),("data[LINE]","13"),("data[CONNECTOR]","wrong"),(prefix+"[chat][id]","999"),(prefix+"[message][text]","x"*4097)):
        assert post(dict(fields,**{key:value}))==403
    with monkeypatch.context() as patch:
        def fail(*args,**kwargs):
            raise RuntimeError("audit failure")
        patch.setattr(replies,"_append",fail)
        assert post(fields)==403
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT count(*) FROM bitrix_reply").fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0]==0
    with ThreadPoolExecutor(max_workers=2) as ex:
        assert list(ex.map(post,[fields,fields]))==[200,200]
    assert post(dict(fields,**{prefix+"[message][text]":"changed"}))==403
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT count(*) FROM bitrix_reply").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM message WHERE direction='outbound'").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0]==1
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_reply").fetchall()==[]
    from backend.credentials import store
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    token=("123:"+secrets.token_hex(16)).encode()
    store(pool,owner,t,account,"telegram",ring,token)
    sent=[]
    def telegram(request):
        sent.append(request)
        assert request.url.path.endswith("/sendMessage")
        assert json.loads(request.content)["text"]=="reply"
        return httpx.Response(200,json={"ok":True,"result":{"message_id":42}})
    telegram_client=TelegramClient(httpx.MockTransport(telegram))
    assert work_telegram_once(pool,service,t,ring,telegram_client)
    assert post(fields)==200
    assert not work_telegram_once(pool,service,t,ring,telegram_client)
    assert len(sent)==1
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status,attempts FROM outbox").fetchall()==[("accepted",1)]
        assert conn.execute("SELECT count(*) FROM bitrix_delivery").fetchone()[0]==1
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_line SET enabled=false,active=false WHERE tenant_id=%s AND id=%s",(t,binding))
    assert post(dict(fields,**{prefix+"[im][message_id]":"21"}))==403


@pytest.fixture
def reply_case(db,delivery_case):
    import httpx
    from backend.main import create_app
    from backend.connectors.bitrix_replies import EVENT
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    url="https://gateway.example/bitrix/handler"
    client=make(lambda request:httpx.Response(200,json={"result":[]}))
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO bitrix_subscription(tenant_id,installation_id,handler_url,active) VALUES (%s,%s,%s,true)",(t,i,url))
    fields={"event":EVENT,"event_handler_id":"1","ts":"1700000000","data[CONNECTOR]":"pro_gateway_"+account.hex,"data[LINE]":"12"}
    fields.update({"auth["+k+"]":auth[k] for k in ("domain","member_id","application_token","client_endpoint","server_endpoint")})
    p="data[MESSAGES][0]"
    fields.update({p+"[im][chat_id]":"10",p+"[im][message_id]":"20",p+"[message][user_id]":"30",p+"[message][text]":"reply",p+"[chat][id]":"123"})
    return case,url,client,fields,create_app(bitrix_reply_config=(pool,service,t,i,ring,client,url))

@pytest.mark.parametrize("kind",["content","limit","duplicate","unknown","malformed","member","endpoint","server","token","domain","connector","line","disabled","reauthorize","length","chat","cross","batch","echo"])
def test_reply_rejections(db,reply_case,kind,caplog):
    from urllib.parse import urlencode
    from fastapi.testclient import TestClient
    from backend.main import create_app
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    p="data[MESSAGES][0]"
    changes={"unknown":("unknown","x"),"malformed":("event","bad"),"member":("auth[member_id]","wrong"),"endpoint":("auth[client_endpoint]","https://wrong/"),"server":("auth[server_endpoint]","https://wrong/"),"token":("auth[application_token]","wrong"),"domain":("auth[domain]","wrong"),"connector":("data[CONNECTOR]","wrong"),"line":("data[LINE]","13"),"length":(p+"[message][text]","x"*4097),"chat":(p+"[chat][id]","999"),"echo":("event","ONIMCONNECTORMESSAGESENT")}
    if kind in changes:
        k,v=changes[kind]; fields[k]=v
    if kind=="batch":
        fields.update({k.replace("[0]","[1]"):v for k,v in list(fields.items()) if k.startswith(p)})
        fields["data[MESSAGES][1][im][message_id]"]="21"
        fields["data[MESSAGES][1][chat][id]"]="999"
    if kind=="cross":
        app=create_app(bitrix_reply_config=(pool,service,foreign,i,ring,client,url))
    with psycopg.connect(db[0]) as conn:
        if kind=="disabled":
            conn.execute("UPDATE bitrix_line SET enabled=false,active=false WHERE tenant_id=%s AND id=%s",(t,binding))
        if kind=="reauthorize":
            conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s AND id=%s",(t,i))
    body=urlencode(fields)
    if kind=="duplicate": body+="&event=ONIMCONNECTORMESSAGEADD"
    if kind=="limit": body="x"*262145
    with TestClient(app) as tc:
        response=tc.post("/bitrix/handler",content=body,headers={"content-type":"application/json" if kind=="content" else "application/x-www-form-urlencoded"})
    assert response.status_code==({"content":400,"limit":413}.get(kind,403))
    assert auth["application_token"] not in response.text+caplog.text
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT count(*) FROM bitrix_reply").fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM message WHERE direction='outbound'").fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0]==0

@pytest.mark.parametrize("change",["nonce","status","reservation","handler"])
def test_reply_subscription_fence(db,reply_case,change):
    import httpx
    from threading import Event
    from backend.connectors.bitrix_replies import subscribe,EVENT
    from backend.connectors.bitrix import BitrixError
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    entered,release=Event(),Event()
    def handler(request):
        entered.set()
        assert release.wait(10)
        return httpx.Response(200,json={"result":[{"event":EVENT,"handler":url,"offline":0}]})
    with ThreadPoolExecutor(max_workers=2) as ex:
        first=ex.submit(subscribe,pool,owner,service,t,i,ring,make(handler),url)
        try:
            assert entered.wait(10)
            with pytest.raises(BitrixError):
                subscribe(pool,owner,service,t,i,ring,client,url)
            with psycopg.connect(db[0]) as conn:
                if change=="nonce":
                    conn.execute("UPDATE bitrix_installation SET nonce=%s WHERE tenant_id=%s AND id=%s",(secrets.token_bytes(12),t,i))
                elif change=="status":
                    conn.execute("UPDATE bitrix_installation SET status='reauthorize' WHERE tenant_id=%s AND id=%s",(t,i))
                elif change=="reservation":
                    conn.execute("UPDATE bitrix_subscription SET reservation=%s WHERE tenant_id=%s AND installation_id=%s",(uuid4(),t,i))
                else:
                    conn.execute("UPDATE bitrix_subscription SET handler_url='https://other.example/bitrix/handler' WHERE tenant_id=%s AND installation_id=%s",(t,i))
        finally:
            release.set()
        with pytest.raises(BitrixError):
            first.result(timeout=10)
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT active FROM bitrix_subscription").fetchone()==(False,)


@pytest.mark.parametrize("kind",["get_error","bind_error","reconcile"])
def test_reply_subscription_errors(db,reply_case,kind):
    import httpx
    from backend.connectors.bitrix_replies import subscribe,EVENT
    from backend.connectors.bitrix import BitrixError
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    calls=[]
    def handler(request):
        method=request.url.path.split("/")[-1]
        calls.append(method)
        if kind=="get_error" or method=="event.bind":
            return httpx.Response(400,json={"error":"ERROR_CORE"})
        return httpx.Response(200,json={"result":[{"event":EVENT,"handler":url,"offline":0}] if kind=="reconcile" and "event.bind" in calls else []})
    if kind=="reconcile":
        assert subscribe(pool,owner,service,t,i,ring,make(handler),url)
    else:
        with pytest.raises(BitrixError):
            subscribe(pool,owner,service,t,i,ring,make(handler),url)
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT active,reservation FROM bitrix_subscription").fetchone()==(kind=="reconcile",None)
    assert calls.count("event.bind")== (0 if kind=="get_error" else 1)

def test_reply_rls_grants(db,reply_case):
    from backend.connectors.bitrix_replies import receive_replies,parse_event
    from urllib.parse import urlencode
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    receive_replies(pool,service,t,i,ring,client,url,parse_event(urlencode(fields).encode()))
    with pool.connection() as conn:
        for table in ("bitrix_subscription","bitrix_reply"):
            assert conn.execute("SELECT * FROM "+table).fetchall()==[]
        assert conn.execute("SELECT count(*) FROM pg_class WHERE relname IN ('bitrix_subscription','bitrix_reply') AND relrowsecurity AND relforcerowsecurity").fetchone()[0]==2
    with tenant_transaction(pool,foreign) as conn:
        for table in ("bitrix_subscription","bitrix_reply"):
            assert conn.execute("SELECT * FROM "+table).fetchall()==[]
        assert conn.execute("UPDATE bitrix_subscription SET active=false WHERE tenant_id=%s",(t,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_subscription(tenant_id,installation_id,handler_url) VALUES (%s,%s,%s)",(t,i,url))
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_reply VALUES (%s,%s,1,1,%s,%s)",(t,i,"a"*64,uuid4()))
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("UPDATE bitrix_subscription SET active=true WHERE tenant_id=%s",(t,)).rowcount==1
        for statement in ("DELETE FROM bitrix_subscription","TRUNCATE bitrix_subscription","DELETE FROM bitrix_reply","TRUNCATE bitrix_reply","UPDATE bitrix_reply SET payload_hash='x'"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                conn.execute(statement)


@pytest.mark.parametrize("kind",["valid","wrong","cross","rollback","processing"])
def test_lifecycle_uninstall(db,reply_case,kind,monkeypatch,caplog):
    from urllib.parse import urlencode
    from fastapi.testclient import TestClient
    from backend.main import create_app
    from backend.connectors.bitrix_replies import receive_replies,parse_event
    from backend.connectors import bitrix_lifecycle as lifecycle
    from backend.queue import claim,finish
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    receive_replies(pool,service,t,i,ring,client,url,parse_event(urlencode(fields).encode()))
    job=claim(pool,service,t,telegram_only=True) if kind=="processing" else None
    data={k:v for k,v in fields.items() if k.startswith("auth[")}
    data["event"]="ONAPPUNINSTALL"
    data["data[CLEAN]"]="Y"
    if kind=="wrong":data["auth[application_token]"]="wrong"
    if kind=="rollback":
        def fail(*a,**kw):raise RuntimeError("audit failure")
        monkeypatch.setattr(lifecycle,"_append",fail)
    app=create_app(bitrix_uninstall_config=(pool,service,foreign if kind=="cross" else t,i,ring,client))
    good=kind in ("valid","processing")
    with TestClient(app) as tc:
        for _ in range(2):
            response=tc.post("/bitrix/uninstall",content=urlencode(data),headers={"content-type":"application/x-www-form-urlencoded"})
            assert response.status_code==(200 if good else 403)
            assert auth["application_token"] not in response.text+caplog.text
    if job:assert not finish(pool,service,t,job,"accepted",provider_message_id="42")
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM bitrix_installation").fetchone()==("uninstalled" if good else "active",)
        assert conn.execute("SELECT count(*) FROM bitrix_cleanup").fetchone()[0]==(3 if good else 0)
        assert conn.execute("SELECT status FROM outbox").fetchone()==("uncertain" if job else "failed" if good else "pending",)
        assert conn.execute("SELECT count(*) FROM bitrix_reply").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM bitrix_receipt").fetchone()[0]==0
    if good:
        with pytest.raises(psycopg.Error),psycopg.connect(db[0]) as conn:
            conn.execute("UPDATE bitrix_installation SET status='active',uninstalled_at=NULL WHERE tenant_id=%s AND id=%s",(t,i))

@pytest.mark.parametrize("kind",["success","revoked","timeout"])
def test_lifecycle_cleanup(db,reply_case,kind,caplog):
    import httpx
    from backend.connectors.bitrix_lifecycle import authorized_disable
    from backend.connectors.bitrix_cleanup import work_once
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    assert authorized_disable(pool,owner,t,i)
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        if kind=="timeout":raise httpx.ReadTimeout("secret "+auth["access_token"])
        return httpx.Response(401 if kind=="revoked" else 200,json={"error":"expired_token"} if kind=="revoked" else {"result":{"count":1} if request.url.path.endswith("event.unbind") else {"result":True} if request.url.path.endswith("imconnector.unregister") else True})
    for _ in range(3):assert work_once(pool,service,t,i,ring,make(handler))
    assert not work_once(pool,service,t,i,ring,make(handler))
    assert len(calls)==3
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT DISTINCT status FROM bitrix_cleanup").fetchall()==[({"success":"accepted","revoked":"unavailable","timeout":"uncertain"}[kind],)]
    assert auth["access_token"] not in caplog.text

@pytest.mark.parametrize("kind",["success","retry","failed","timeout","stale"])
def test_lifecycle_receipt(db,reply_case,kind,caplog):
    import httpx,json
    from urllib.parse import urlencode
    from backend.connectors.bitrix_replies import receive_replies,parse_event
    from backend.connectors.bitrix_receipts import work_once
    from backend.queue import claim,finish
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    receive_replies(pool,service,t,i,ring,client,url,parse_event(urlencode(fields).encode()))
    assert not work_once(pool,service,t,i,ring,client)
    job=claim(pool,service,t,telegram_only=True)
    assert finish(pool,service,t,job,"accepted",provider_message_id="42")
    assert not finish(pool,service,t,job,"accepted",provider_message_id="42")
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        data=json.loads(request.content)
        assert data["MESSAGES"][0]["message"]["id"]==["42"]
        if kind=="timeout":raise httpx.ReadTimeout("secret "+auth["access_token"])
        if kind=="stale":
            with psycopg.connect(db[0]) as conn:
                conn.execute("UPDATE bitrix_receipt SET lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s",(t,))
        return httpx.Response({"retry":429,"failed":400}.get(kind,200),json={"result":{"SUCCESS":True}})
    assert work_once(pool,service,t,i,ring,make(handler))
    assert not work_once(pool,service,t,i,ring,make(handler))
    assert len(calls)==1
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status,attempts FROM bitrix_receipt").fetchall()==[({"success":"accepted","retry":"pending","failed":"failed","timeout":"uncertain","stale":"uncertain"}[kind],1)]
    assert auth["access_token"] not in caplog.text


def test_lifecycle_rls(db,reply_case):
    from backend.connectors.bitrix_lifecycle import authorized_disable
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    authorized_disable(pool,owner,t,i)
    with pool.connection() as conn:
        assert conn.execute("SELECT * FROM bitrix_cleanup").fetchall()==[]
        assert conn.execute("SELECT * FROM bitrix_receipt").fetchall()==[]
        assert conn.execute("SELECT count(*) FROM pg_class WHERE relname IN ('bitrix_cleanup','bitrix_receipt') AND relrowsecurity AND relforcerowsecurity").fetchone()[0]==2
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_cleanup").fetchall()==[]
        assert conn.execute("UPDATE bitrix_cleanup SET status='failed' WHERE tenant_id=%s",(t,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_cleanup(tenant_id,installation_id,id,kind,target) VALUES (%s,%s,%s,'unbind','x')",(t,i,uuid4()))
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_receipt(tenant_id,message_id) VALUES (%s,%s)",(t,uuid4()))
    with tenant_transaction(pool,t) as conn:
        for table in ("bitrix_cleanup","bitrix_receipt"):
            for action in ("DELETE FROM ","TRUNCATE "):
                with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                    conn.execute(action+table)


def test_cleanup_concurrent_fence(db,reply_case):
    import httpx
    from threading import Event
    from backend.connectors.bitrix_lifecycle import authorized_disable
    from backend.connectors.bitrix_cleanup import work_once
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    authorized_disable(pool,owner,t,i)
    with psycopg.connect(db[0]) as conn:
        conn.execute("UPDATE bitrix_cleanup SET status='failed' WHERE tenant_id=%s AND kind!='unbind'",(t,))
    entered,release=Event(),Event()
    calls=[]
    def handler(request):
        calls.append(request)
        entered.set()
        assert release.wait(10)
        return httpx.Response(200,json={"result":{"count":1}})
    with ThreadPoolExecutor(max_workers=2) as ex:
        first=ex.submit(work_once,pool,service,t,i,ring,make(handler))
        try:
            assert entered.wait(10)
            assert not work_once(pool,service,t,i,ring,make(handler))
            with psycopg.connect(db[0]) as conn:
                conn.execute("UPDATE bitrix_cleanup SET lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s AND kind='unbind'",(t,))
            assert not work_once(pool,service,t,i,ring,make(handler))
        finally:release.set()
        assert first.result(timeout=10)
    assert len(calls)==1
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM bitrix_cleanup WHERE kind='unbind'").fetchone()==("uncertain",)
        assert conn.execute("SELECT status FROM bitrix_installation").fetchone()==("uninstalled",)

def test_uninstall_during_telegram_http(db,reply_case):
    import httpx
    from threading import Event
    from urllib.parse import urlencode
    from backend.credentials import store
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    from backend.connectors.bitrix_replies import receive_replies,parse_event
    from backend.connectors.bitrix_lifecycle import uninstall
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    receive_replies(pool,service,t,i,ring,client,url,parse_event(urlencode(fields).encode()))
    store(pool,owner,t,account,"telegram",ring,b"123:mocktoken")
    entered,release=Event(),Event()
    def handler(request):
        entered.set()
        assert release.wait(10)
        return httpx.Response(200,json={"ok":True,"result":{"message_id":42}})
    with ThreadPoolExecutor(max_workers=2) as ex:
        first=ex.submit(work_telegram_once,pool,service,t,ring,TelegramClient(httpx.MockTransport(handler)))
        try:
            assert entered.wait(10)
            assert uninstall(pool,service,t,i,ring,client,auth)
        finally:release.set()
        assert not first.result(timeout=10)
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status,provider_message_id FROM outbox").fetchone()==("uncertain",None)
        assert conn.execute("SELECT count(*) FROM bitrix_receipt").fetchone()[0]==0

def test_receipt_retry_exhaustion(db,reply_case):
    import httpx
    from urllib.parse import urlencode
    from backend.connectors.bitrix_replies import receive_replies,parse_event
    from backend.connectors.bitrix_receipts import work_once
    from backend.queue import claim,finish
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    receive_replies(pool,service,t,i,ring,client,url,parse_event(urlencode(fields).encode()))
    assert finish(pool,service,t,claim(pool,service,t,telegram_only=True),"accepted",provider_message_id="42")
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(503)
    for _ in range(5):
        assert work_once(pool,service,t,i,ring,make(handler))
        with psycopg.connect(db[0]) as conn:
            conn.execute("UPDATE bitrix_receipt SET next_attempt_at=now() WHERE tenant_id=%s",(t,))
    assert not work_once(pool,service,t,i,ring,make(handler))
    assert len(calls)==5
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status,attempts FROM bitrix_receipt").fetchone()==("failed",5)
    with pool.connection() as conn:
        assert conn.execute("SELECT * FROM bitrix_receipt").fetchall()==[]
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_receipt").fetchall()==[]
        assert conn.execute("UPDATE bitrix_receipt SET status='accepted' WHERE tenant_id=%s",(t,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_receipt(tenant_id,message_id) VALUES (%s,%s)",(t,uuid4()))


def test_terminal_installation_api(db,reply_case):
    from urllib.parse import urlencode
    from fastapi.testclient import TestClient
    from backend.main import create_app
    from backend.connectors.bitrix_lifecycle import authorized_disable
    from backend.connectors.bitrix import refresh_if_needed,BitrixError
    from backend.connectors.bitrix_lines import bind_line,set_binding_enabled,configure_line
    from backend.connectors.bitrix_replies import subscribe
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    assert authorized_disable(pool,owner,t,i)
    import httpx
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(200,json={"result":{"CODE":client.client_id}})
    client=make(handler)
    app=create_app(bitrix_config=(pool,owner,t,ring,client))
    data={"event":"ONAPPINSTALL",**{"auth["+k+"]":v for k,v in auth.items()}}
    with TestClient(app) as tc:
        assert tc.post("/bitrix/install",content=urlencode(data),headers={"content-type":"application/x-www-form-urlencoded"}).status_code==403
    for operation in (
        lambda:refresh_if_needed(pool,service,t,i,ring,client),
        lambda:bind_line(pool,owner,t,i,12,account),
        lambda:set_binding_enabled(pool,owner,t,binding,True),
        lambda:configure_line(pool,owner,service,t,binding,ring,client,"https://gateway.example/placement",{}),
        lambda:subscribe(pool,owner,service,t,i,ring,client,url)):
        with pytest.raises(BitrixError):operation()
    assert len(calls)==1
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM bitrix_installation").fetchone()==("uninstalled",)
        assert conn.execute("SELECT active,enabled,provisioning_reservation FROM bitrix_line").fetchone()==(False,False,None)
        assert conn.execute("SELECT active,reservation FROM bitrix_subscription").fetchone()==(False,None)

def test_lifecycle_upgrade_011_to_013(tmp_path):
    import shutil
    name="gateway_upgrade_"+uuid4().hex
    with psycopg.connect(DSN,autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            dsn=make_conninfo(DSN,dbname=name)
            paths=sorted(Path("migrations").glob("[0-9]*.sql"))
            for p in paths[:11]:shutil.copyfile(p,tmp_path/p.name)
            assert migrate(dsn,tmp_path)==11
            t,i,a,c,m=[uuid4() for _ in range(5)]
            with psycopg.connect(dsn) as conn:
                conn.execute("INSERT INTO tenant VALUES (%s,'upgrade')",(t,))
                conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','upgrade')",(t,a))
                conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'123')",(t,a,c))
                conn.execute("INSERT INTO bitrix_installation(tenant_id,id,domain,member_id,status,client_id,expires_at,key_version,nonce,ciphertext) VALUES (%s,%s,'upgrade.bitrix24.ru','upgrade','active','app',now(),1,%s,%s)",(t,i,b"0"*12,b"0"*16))
                conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'outbound','upgrade','preserve')",(t,a,c,m))
                conn.execute("INSERT INTO outbox(tenant_id,message_id,status,provider_message_id) VALUES (%s,%s,'accepted','42')",(t,m))
                conn.execute("INSERT INTO bitrix_reply VALUES (%s,%s,1,2,%s,%s)",(t,i,"a"*64,m))
            for p in paths[11:13]:shutil.copyfile(p,tmp_path/p.name)
            assert migrate(dsn,tmp_path)==2
            assert migrate(dsn,tmp_path)==0
            with psycopg.connect(dsn) as conn:
                assert conn.execute("SELECT status,uninstalled_at FROM bitrix_installation").fetchone()==("active",None)
                assert conn.execute("SELECT body FROM message").fetchone()==("preserve",)
                assert conn.execute("SELECT status,provider_message_id,accepted_at FROM outbox").fetchone()==("accepted","42",None)
                assert conn.execute("SELECT message_id,binding_id FROM bitrix_reply").fetchone()==(m,None)
                assert conn.execute("SELECT count(*) FROM bitrix_receipt").fetchone()[0]==0
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_uninstall_subscription_cleanup(db,reply_case):
    import httpx,json
    from backend.connectors.bitrix_lifecycle import subscribe_uninstall,uninstall
    from backend.connectors.bitrix_cleanup import work_once
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    target="https://gateway.example/bitrix/uninstall"
    registered=[]
    removed=[]
    def handler(request):
        method=request.url.path.split("/")[-1]
        data=json.loads(request.content)
        if method=="event.get":result=registered
        elif method=="event.bind":
            assert data["event"]=="ONAPPUNINSTALL" and data["handler"]==target
            registered.append({"event":data["event"],"handler":target,"offline":0})
            result=True
        elif method=="event.unbind":
            removed.append((data["event"],data["handler"]))
            result={"count":1}
        elif method=="imconnector.activate":
            assert data["ACTIVE"]=="0"
            result=True
        else:
            assert method=="imconnector.unregister"
            result={"result":True}
        return httpx.Response(200,json={"result":result})
    client=make(handler)
    assert subscribe_uninstall(pool,owner,service,t,i,ring,client,target)
    assert subscribe_uninstall(pool,owner,service,t,i,ring,client,target)
    assert len(registered)==1
    assert uninstall(pool,service,t,i,ring,client,auth)
    assert not uninstall(pool,service,t,i,ring,client,auth)
    for _ in range(4):assert work_once(pool,service,t,i,ring,client)
    assert not work_once(pool,service,t,i,ring,client)
    assert set(removed)=={("ONAPPUNINSTALL",target),("ONIMCONNECTORMESSAGEADD",url)}
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT uninstall_active,uninstall_reservation FROM bitrix_subscription").fetchone()==(False,None)
        assert conn.execute("SELECT count(*) FROM bitrix_cleanup WHERE status='accepted'").fetchone()[0]==4

def test_receipt_populated_full_rls(db,reply_case):
    from urllib.parse import urlencode
    from backend.connectors.bitrix_replies import receive_replies,parse_event
    from backend.queue import claim,finish
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    receive_replies(pool,service,t,i,ring,client,url,parse_event(urlencode(fields).encode()))
    job=claim(pool,service,t,telegram_only=True)
    assert finish(pool,service,t,job,"accepted",provider_message_id="42")
    mid=job[0]
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT message_id,status FROM bitrix_receipt").fetchall()==[(mid,"pending")]
    with psycopg.connect(db[1]) as conn:
        assert conn.execute("SELECT * FROM bitrix_receipt").fetchall()==[]
        assert conn.execute("UPDATE bitrix_receipt SET status='failed' WHERE tenant_id=%s AND message_id=%s",(t,mid)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_receipt(tenant_id,message_id) VALUES (%s,%s)",(t,mid))
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM bitrix_receipt").fetchall()==[]
        assert conn.execute("UPDATE bitrix_receipt SET status='failed' WHERE tenant_id=%s AND message_id=%s",(t,mid)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO bitrix_receipt(tenant_id,message_id) VALUES (%s,%s)",(t,mid))
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT message_id,status FROM bitrix_receipt").fetchall()==[(mid,"pending")]


@pytest.mark.parametrize("kind",["private","null","group","cross","conflict","rollback"])
def test_crm_binding_request(db,delivery_case,kind,monkeypatch):
    from backend import crm_binding as crm
    from backend.auth import AccessDenied
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type=%s WHERE tenant_id=%s AND id=%s",(None if kind=="null" else "group" if kind=="group" else "private",t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
    key=uuid4()
    def request(entity="deal"):
        return crm.request_binding(pool,owner,foreign if kind=="cross" else t,i,account,conv,key,entity_type=entity)
    if kind=="rollback":
        def fail(*a,**kw):raise RuntimeError("audit failure")
        monkeypatch.setattr(crm,"_append",fail)
        with pytest.raises(RuntimeError):request()
    elif kind in ("null","group","cross"):
        with pytest.raises(AccessDenied):request()
    else:
        first=request()
        assert request()==first
        if kind=="conflict":
            with pytest.raises(crm.BindingConflict):request("lead")
        assert len(crm.read_bindings(pool,owner,t,account))==1
    with tenant_transaction(pool,t) as conn:
        for table in ("crm_identity","crm_binding","crm_operation"):
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==(1 if kind in ("private","conflict") else 0)
    with tenant_transaction(pool,foreign) as conn:
        for table in ("crm_identity","crm_binding","crm_operation"):
            assert conn.execute("SELECT * FROM "+table).fetchall()==[]
            assert conn.execute("UPDATE "+table+" SET id=id WHERE tenant_id=%s",(t,)).rowcount==0
    with pool.connection() as conn:
        for table in ("crm_identity","crm_binding","crm_operation"):
            assert conn.execute("SELECT * FROM "+table).fetchall()==[]
            for action in ("DELETE FROM ","TRUNCATE "):
                with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                    conn.execute(action+table)


@pytest.mark.parametrize("kind",["create","reuse","conflict","timeout","visibility","retry","uninstall","expiry","rate","reconcile"])
def test_crm_sync_worker(db,delivery_case,kind):
    import httpx,json
    from backend.crm_binding import request_binding
    from backend.crm_sync import work_once
    from backend.connectors.crm import CRMClient
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type='private' WHERE tenant_id=%s AND id=%s",(t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
    def request():
        return request_binding(pool,owner,t,i,account,conv,uuid4(),contact_fields={"name":"Actual"},entity_fields={"title":"Project"})
    op,bid=request()
    calls=[]
    remote={}
    def handler(req):
        entity,action=req.url.path.split(".")[-2:]
        data=json.loads(req.content)
        calls.append((entity,action))
        if action=="list":
            key=data["filter"][1][2]
            ids=[11,12] if kind=="conflict" else [11 if entity=="contact" else 22] if kind=="reuse" else [remote[key]] if key in remote else []
            if kind=="retry":return httpx.Response(503)
            if kind=="rate":return httpx.Response(429,headers={"Retry-After":"120"})
            return httpx.Response(200,json={"result":{"items":[{"id":x,"originatorId":"pro_gateway","originId":key} for x in ids]}})
        if kind=="timeout":raise httpx.ReadTimeout("secret",request=req)
        if kind=="reconcile" and entity=="contact":
            remote[data["fields"]["originId"]]=11
            raise httpx.ReadTimeout("secret",request=req)
        if kind=="expiry":
            with psycopg.connect(db[0]) as conn:
                conn.execute("UPDATE crm_operation SET lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,op))
        if kind=="uninstall":
            from backend.connectors.bitrix_lifecycle import authorized_disable
            assert authorized_disable(pool,owner,t,i)
        value=11 if entity=="contact" else 22
        remote[data["fields"]["originId"]]=value
        return httpx.Response(200,json={"result":{"id":value}})
    client=CRMClient(auth["domain"],"test-token",("crm",),httpx.MockTransport(handler))
    assert work_once(pool,service,t,i,client,visibility_verified=kind!="visibility")
    expected={"create":"accepted","reuse":"accepted","conflict":"conflict","timeout":"uncertain","visibility":"uncertain","retry":"pending","uninstall":"uncertain","expiry":"processing","rate":"pending","reconcile":"uncertain"}[kind]
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM crm_operation WHERE id=%s",(op,)).fetchone()[0]==expected
        if kind in ("create","reuse"):
            assert conn.execute("SELECT crm_entity_id FROM crm_binding WHERE id=%s",(bid,)).fetchone()[0]==22
    if kind in ("timeout","reconcile"):
        second,_=request()
        assert work_once(pool,service,t,i,client,visibility_verified=True)
        assert calls.count(("contact","add"))==1
        if kind=="reconcile":
            with tenant_transaction(pool,t) as conn:
                assert conn.execute("SELECT status FROM crm_operation WHERE id=%s",(second,)).fetchone()[0]=="accepted"
    if kind=="reuse":assert all(action=="list" for _,action in calls)
    with tenant_transaction(pool,foreign) as conn:
        assert conn.execute("SELECT * FROM crm_operation").fetchall()==[]


def test_crm_concurrent_intent(db,delivery_case):
    import httpx,json,threading
    from concurrent.futures import ThreadPoolExecutor
    from backend.crm_binding import request_binding
    from backend.crm_sync import work_once
    from backend.connectors.crm import CRMClient
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type='private' WHERE tenant_id=%s AND id=%s",(t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
    def request():
        return request_binding(pool,owner,t,i,account,conv,uuid4(),contact_fields={"name":"Actual"},entity_fields={"title":"Project"})
    first,bid=request()
    second,_=request()
    entered=threading.Event()
    release=threading.Event()
    calls=[]
    remote={}
    def handler(req):
        entity,action=req.url.path.split(".")[-2:]
        data=json.loads(req.content)
        if action=="list":
            key=data["filter"][1][2]
            items=[{"id":remote[key],"originatorId":"pro_gateway","originId":key}] if key in remote else []
            return httpx.Response(200,json={"result":{"items":items}})
        calls.append(entity)
        if entity=="contact":
            entered.set()
            assert release.wait(10)
        value=11 if entity=="contact" else 22
        remote[data["fields"]["originId"]]=value
        return httpx.Response(200,json={"result":{"id":value}})
    def work():
        return work_once(pool,service,t,i,CRMClient(auth["domain"],"test-token",("crm",),httpx.MockTransport(handler)),visibility_verified=True)
    with ThreadPoolExecutor(max_workers=2) as ex:
        a=ex.submit(work)
        try:
            assert entered.wait(10)
            assert ex.submit(work).result(timeout=10)
        finally:release.set()
        assert a.result(timeout=10)
    assert calls==["contact","deal"]
    third,_=request()
    assert work()
    assert calls==["contact","deal"]
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM crm_operation WHERE id=%s",(third,)).fetchone()[0]=="accepted"


def test_crm_sync_populated_rls(db,delivery_case):
    from backend.crm_binding import request_binding
    from backend.crm_sync import claim
    from backend.auth import AccessDenied
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type='private' WHERE tenant_id=%s AND id=%s",(t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
    op,bid=request_binding(pool,owner,t,i,account,conv,uuid4())
    with pytest.raises(AccessDenied):claim(pool,owner,t,i)
    tables=("crm_identity","crm_binding","crm_operation")
    with tenant_transaction(pool,t) as conn:
        for table in tables:
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==1
            assert conn.execute("UPDATE "+table+" SET id=id").rowcount==1
    for context in (None,foreign):
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",("" if context is None else str(context),))
                for table in tables:
                    assert conn.execute("SELECT * FROM "+table).fetchall()==[]
                    assert conn.execute("UPDATE "+table+" SET id=id WHERE tenant_id=%s",(t,)).rowcount==0
                inserts=[
                    ("INSERT INTO crm_identity(tenant_id,id,installation_id,account_id,external_subject_id,origin_key) VALUES (%s,%s,%s,%s,'999',%s)",(t,uuid4(),i,account,uuid4())),
                    ("INSERT INTO crm_binding(tenant_id,id,installation_id,account_id,conversation_id,identity_id,origin_key) VALUES (%s,%s,%s,%s,%s,%s,%s)",(t,uuid4(),i,account,conv,uuid4(),uuid4())),
                    ("INSERT INTO crm_operation(tenant_id,id,binding_id,request_key) VALUES (%s,%s,%s,%s)",(t,uuid4(),bid,uuid4()))]
                for sql,args in inserts:
                    with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():conn.execute(sql,args)
                for table in tables:
                    for action in ("DELETE FROM ","TRUNCATE "):
                        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():conn.execute(action+table)


@pytest.mark.parametrize("stage",["contact","deal"])
def test_crm_expired_concurrent_create(db,delivery_case,stage):
    import httpx,json,threading
    from concurrent.futures import ThreadPoolExecutor
    from backend.crm_binding import request_binding
    from backend.crm_sync import work_once
    from backend.connectors.crm import CRMClient
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type='private' WHERE tenant_id=%s AND id=%s",(t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
    def request():
        return request_binding(pool,owner,t,i,account,conv,uuid4(),contact_fields={"name":"Actual"},entity_fields={"title":"Project"})
    first,bid=request()
    entered=threading.Event()
    release=threading.Event()
    calls=[]
    remote={}
    def handler(req):
        entity,action=req.url.path.split(".")[-2:]
        data=json.loads(req.content)
        if action=="list":
            key=data["filter"][1][2]
            items=[{"id":remote[key],"originatorId":"pro_gateway","originId":key}] if key in remote else []
            return httpx.Response(200,json={"result":{"items":items}})
        calls.append(entity)
        if entity==stage:
            entered.set()
            assert release.wait(10)
        value=11 if entity=="contact" else 22
        remote[data["fields"]["originId"]]=value
        return httpx.Response(200,json={"result":{"id":value}})
    def work():
        return work_once(pool,service,t,i,CRMClient(auth["domain"],"test-token",("crm",),httpx.MockTransport(handler)),visibility_verified=True)
    with ThreadPoolExecutor(max_workers=2) as ex:
        a=ex.submit(work)
        try:
            assert entered.wait(10)
            with psycopg.connect(db[0]) as conn:
                conn.execute("UPDATE crm_operation SET lease_expires_at=now()-interval '1 second' WHERE tenant_id=%s AND id=%s",(t,first))
            second,_=request()
            assert ex.submit(work).result(timeout=10)
        finally:release.set()
        assert a.result(timeout=10)
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status,lease_token FROM crm_operation WHERE id=%s",(first,)).fetchone()==("uncertain",None)
        assert conn.execute("SELECT status FROM crm_operation WHERE id=%s",(second,)).fetchone()==("uncertain",)
        assert conn.execute("SELECT create_intent,crm_contact_id FROM crm_identity").fetchone()==(True,None if stage=="contact" else 11)
        assert conn.execute("SELECT create_intent,crm_entity_id FROM crm_binding").fetchone()==(stage=="deal",None)
    third,_=request()
    assert work()
    assert calls==["contact","deal"]
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM crm_operation WHERE id=%s",(third,)).fetchone()==("accepted",)
        assert conn.execute("SELECT status FROM crm_operation WHERE id=%s",(first,)).fetchone()==("uncertain",)


@pytest.mark.parametrize("role,assigned,active,can_request,can_read,can_sync",[
    ("owner",False,True,True,True,False),
    ("admin",False,True,True,True,False),
    ("operator",True,True,True,True,False),
    ("operator",False,True,False,False,False),
    ("auditor",False,True,False,True,False),
    ("service",False,True,False,True,True),
    ("owner",False,False,False,False,False),
    (None,False,True,False,False,False)])
def test_crm_permission_matrix(db,delivery_case,role,assigned,active,can_request,can_read,can_sync):
    from backend.crm_binding import request_binding,read_bindings,BindingConflict
    from backend.crm_sync import claim
    from backend.auth import AccessDenied
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    actor=uuid4()
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type='private' WHERE tenant_id=%s AND id=%s",(t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
        conn.execute("INSERT INTO app_user(id,active) VALUES (%s,%s)",(actor,active))
        if role:
            conn.execute("INSERT INTO membership(tenant_id,user_id,role,active) VALUES (%s,%s,%s,true)",(t,actor,role))
        if assigned:
            conn.execute("INSERT INTO membership_account(tenant_id,user_id,account_id) VALUES (%s,%s,%s)",(t,actor,account))
    key=uuid4()
    def request(fields=None):
        return request_binding(pool,actor,t,i,account,conv,key,contact_fields=fields or {"name":"Actual"},entity_fields={"title":"Project"})
    if can_request:
        result=request()
        assert request()==result
        with pytest.raises(BindingConflict):request({"name":"Changed"})
        with pytest.raises(ValueError):request({"phone":"invented"})
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT contact_fields,entity_fields FROM crm_operation WHERE id=%s",(result[0],)).fetchone()==({"name":"Actual"},{"title":"Project"})
    else:
        with pytest.raises(AccessDenied):request()
    if can_read:assert len(read_bindings(pool,actor,t,account))==int(can_request)
    else:
        with pytest.raises(AccessDenied):read_bindings(pool,actor,t,account)
    if can_sync:
        request_binding(pool,owner,t,i,account,conv,uuid4())
        assert claim(pool,actor,t,i)
    else:
        with pytest.raises(AccessDenied):claim(pool,actor,t,i)
    with pytest.raises(AccessDenied):read_bindings(pool,actor,foreign,account)


def test_browser_auth_grants_and_session(db,delivery_case):
    from backend.browser_auth import anonymous,login,principal,logout,AuthError
    from backend.provision_browser import provision
    from psycopg_pool import ConnectionPool
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        provision(conn,owner,"owner-"+owner.hex,"long-test-password")
        with pytest.raises(ValueError):provision(conn,service,"service-"+service.hex,"long-test-password")
    with psycopg.connect(db[1]) as conn:
        for table in ("login_credential","browser_session","login_throttle","auth_audit"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():conn.execute("SELECT * FROM "+table)
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():conn.execute("SELECT * FROM browser_memberships(%s)",(owner,))
    with browser_login_pool(db) as browser:
        with browser.connection() as conn:
            current,session,superuser,bypass=conn.execute("SELECT current_user,session_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
            assert current==session and current.startswith("gateway_browser_test_")
            assert not superuser and not bypass
            assert conn.execute("SELECT pg_has_role(current_user,'gateway_runtime','MEMBER')").fetchone()==(False,)
            assert conn.execute("SELECT pg_has_role(current_user,'gateway_browser_auth','MEMBER')").fetchone()==(True,)
            for table in ("membership","app_user","message","encrypted_credential"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():conn.execute("SELECT * FROM "+table)
            assert conn.execute("SELECT * FROM browser_memberships(%s)",(service,)).fetchall()==[]
        token,csrf=anonymous(browser)
        new,newcsrf=login(browser,token,csrf,"owner-"+owner.hex,"long-test-password","127.0.0.1",b"test-pepper")
        assert new!=token and newcsrf!=csrf
        with pytest.raises(AuthError):principal(browser,token)
        assert principal(browser,new)[:2]==(owner,t)
        with pytest.raises(AuthError):logout(browser,new,csrf)
        logout(browser,new,newcsrf)
        with pytest.raises(AuthError):principal(browser,new)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM auth_audit WHERE user_id=%s AND action IN ('login','logout')",(owner,)).fetchone()[0]==2


@contextmanager
def browser_login_pool(db):
    name="gateway_browser_test_"+uuid4().hex
    password=secrets.token_urlsafe(32)
    with psycopg.connect(db[0],autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB PASSWORD {} IN ROLE gateway_browser_auth").format(sql.Identifier(name),sql.Literal(password)))
        try:
            with ConnectionPool(make_conninfo(db[0],user=name,password=password),min_size=1,max_size=8) as pool:
                yield pool
        finally:
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


@pytest.mark.parametrize("column,age",[("created_at","8 hours"),("last_seen_at","30 minutes"),("revoked_at","0 seconds")])
def test_browser_session_expiry(db,delivery_case,column,age):
    from backend.browser_auth import anonymous,login,principal,digest,AuthError
    from backend.provision_browser import provision
    case,_=delivery_case
    _,t,_,owner,*_=case
    name="expiry-"+owner.hex
    with psycopg.connect(db[0]) as conn:
        provision(conn,owner,name,"long-test-password")
    with browser_login_pool(db) as browser:
        token,csrf=anonymous(browser)
        token,csrf=login(browser,token,csrf,name,"long-test-password","127.0.0.1",secrets.token_bytes(32))
        assert principal(browser,token)[:2]==(owner,t)
        with psycopg.connect(db[0]) as conn:
            conn.execute(sql.SQL("UPDATE browser_session SET {}=clock_timestamp()-%s::interval WHERE verifier=%s").format(sql.Identifier(column)),(age,digest(token)))
        with pytest.raises(AuthError):principal(browser,token)

def test_browser_tenant_rotation_and_reset(db,delivery_case):
    from backend.browser_auth import anonymous,login,principal,switch,AuthError,digest
    from backend.provision_browser import provision
    case,_=delivery_case
    _,t,foreign,owner,*_=case
    name="rotation-"+owner.hex
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(foreign,owner))
        provision(conn,owner,name,"long-test-password")
    with browser_login_pool(db) as browser:
        token,csrf=anonymous(browser)
        token,csrf=login(browser,token,csrf,name,"long-test-password","127.0.0.1",secrets.token_bytes(32))
        assert principal(browser,token)[1] is None
        new,newcsrf=switch(browser,token,csrf,t)
        assert new!=token and newcsrf!=csrf
        with pytest.raises(AuthError):principal(browser,token)
        assert principal(browser,new)[:2]==(owner,t)
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT count(DISTINCT created_at) FROM browser_session WHERE verifier IN (%s,%s)",(digest(token),digest(new))).fetchone()[0]==1
            conn.execute("UPDATE membership SET active=false WHERE tenant_id=%s AND user_id=%s",(t,owner))
        with pytest.raises(AuthError):principal(browser,new)
        with psycopg.connect(db[0]) as conn:
            conn.execute("UPDATE membership SET active=true WHERE tenant_id=%s AND user_id=%s",(t,owner))
            provision(conn,owner,name,"changed-test-password")
        with pytest.raises(AuthError):principal(browser,new)


def test_audit_chronological_equal_timestamp(db,delivery_case):
    from backend.browser_ui import list_page
    from types import SimpleNamespace
    from starlette.datastructures import QueryParams
    case,_=delivery_case
    pool,t,foreign,owner,*_=case
    with psycopg.connect(db[0]) as conn:
        for _ in range(7):
            conn.execute("INSERT INTO audit_event(tenant_id,id,actor_id,action,target_id,result,request_id,created_at) VALUES (%s,%s,%s,'account.manage',%s,'success',%s,'2020-01-01T00:00:00Z')",(t,uuid4(),owner,uuid4(),uuid4()))
        expected=[r[0] for r in conn.execute("SELECT id FROM audit_event WHERE tenant_id=%s ORDER BY created_at DESC,id DESC",(t,)).fetchall()]
    app=SimpleNamespace(state=SimpleNamespace(browser_config=(None,pool,"https://test",b"test-pepper")))
    cursor=None
    seen=[]
    while True:
        params={"limit":"2"}
        if cursor:params["cursor"]=cursor
        request=SimpleNamespace(app=app,query_params=QueryParams(params))
        items,cursor=list_page(request,owner,t,"owner","/ui/audit")
        seen.extend(x["id"] for x in items)
        if not cursor:break
        assert len(seen)<=len(expected)
        with pytest.raises(ValueError):list_page(SimpleNamespace(app=app,query_params=QueryParams({"cursor":cursor})),owner,foreign,"owner","/ui/audit")
    assert seen==expected


def test_anonymous_cleanup(db):
    from backend.browser_auth import anonymous,digest
    with browser_login_pool(db) as browser:
        old,_=anonymous(browser)
        fresh,_=anonymous(browser)
        with psycopg.connect(db[0]) as conn:
            conn.execute("UPDATE browser_session SET last_seen_at=clock_timestamp()-interval '31 minutes' WHERE verifier=%s",(digest(old),))
        anonymous(browser)
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT count(*) FROM browser_session WHERE verifier=%s",(digest(old),)).fetchone()[0]==0
            assert conn.execute("SELECT count(*) FROM browser_session WHERE verifier=%s",(digest(fresh),)).fetchone()[0]==1


def test_telegram_account_setup(db,delivery_case):
    from backend.account_setup import setup_telegram,SetupConflict
    from backend.credentials import Keyring
    case,_=delivery_case
    pool,t,foreign,owner,service,*_=case
    ring=Keyring({1:secrets.token_bytes(32)},1)
    token="987654321:"+secrets.token_urlsafe(32)
    key=uuid4()
    pepper=secrets.token_bytes(32)
    calls=[]
    def verify(value):
        calls.append(value)
        return {"id":987654321,"is_bot":True}
    account,created=setup_telegram(pool,owner,t,service,ring,verify,token,key,pepper)
    assert created
    assert setup_telegram(pool,owner,t,service,ring,verify,token,key,pepper)==(account,False)
    assert len(calls)==1
    with pytest.raises(SetupConflict):
        setup_telegram(pool,owner,t,service,ring,verify,token+"x",key,pepper)
    with psycopg.connect(db[0]) as conn:
        row=conn.execute("SELECT key_version,nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s AND account_id=%s",(t,account)).fetchone()
        assert token.encode() not in bytes(row[2])
        assert ring.decrypt(t,account,"telegram",*row)==token.encode()
        assert conn.execute("SELECT octet_length(secret_hash) FROM telegram_installation WHERE tenant_id=%s AND account_id=%s",(t,account)).fetchone()[0]==32


def test_telegram_setup_denied_and_rollback(db,delivery_case,monkeypatch):
    from backend import account_setup
    from backend.credentials import Keyring
    from backend.auth import AccessDenied
    case,_=delivery_case
    pool,t,foreign,owner,service,*_=case
    ring=Keyring({1:secrets.token_bytes(32)},1)
    token="987654322:"+secrets.token_urlsafe(32)
    key=uuid4()
    pepper=secrets.token_bytes(32)
    calls=[]
    def verify(value):
        calls.append(value)
        return {"id":987654322,"is_bot":True}
    with pytest.raises(AccessDenied):
        account_setup.setup_telegram(pool,service,t,service,ring,verify,token,key,pepper)
    assert not calls
    def fail(*args,**kwargs):raise RuntimeError("injected audit failure")
    monkeypatch.setattr(account_setup,"_append",fail)
    with pytest.raises(RuntimeError):
        account_setup.setup_telegram(pool,owner,t,service,ring,verify,token,key,pepper)
    with psycopg.connect(db[0]) as conn:
        assert not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND external_id='987654322'",(t,)).fetchone()
        assert not conn.execute("SELECT 1 FROM telegram_setup_request WHERE tenant_id=%s AND request_key=%s",(t,key)).fetchone()


def test_local_account_revoke(db,delivery_case):
    from backend.account_lifecycle import revoke_account
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    assert revoke_account(pool,owner,t,account,uuid4())
    assert not revoke_account(pool,owner,t,account,uuid4())
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT active,generation FROM channel_account WHERE tenant_id=%s AND id=%s",(t,account)).fetchone()==(False,2)


def test_reactive_reply_idempotency(db,delivery_case):
    from backend.auth import reactive_reply,ReplyConflict,AccessDenied
    from backend.account_lifecycle import revoke_account
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conversation=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
    key=uuid4()
    reply,created=reactive_reply(pool,owner,t,account,conversation,"reply",key)
    assert created
    assert reactive_reply(pool,owner,t,account,conversation,"reply",key)==(reply,False)
    with pytest.raises(ReplyConflict):
        reactive_reply(pool,owner,t,account,conversation,"different",key)
    with pytest.raises(AccessDenied):
        reactive_reply(pool,service,t,account,conversation,"reply",uuid4())
    with pytest.raises(AccessDenied):
        reactive_reply(pool,owner,t,account,uuid4(),"reply",uuid4())
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()[0]==1
    revoke_account(pool,owner,t,account,uuid4())
    with pytest.raises(AccessDenied):
        reactive_reply(pool,owner,t,account,conversation,"reply",uuid4())


def test_replay_fails_closed(db,delivery_case):
    from backend.replay import preview,confirm,ReplayUnavailable
    from backend.auth import AccessDenied
    case,mid=delivery_case
    pool,t,foreign,owner,service,*_=case
    with pytest.raises(ReplayUnavailable):
        preview(pool,owner,t,mid,"session")
    with pytest.raises(ReplayUnavailable):
        confirm(pool,owner,t,mid,"session","nonce",uuid4(),"retry")
    with pytest.raises(AccessDenied):
        preview(pool,service,t,mid,"session")


def test_revoke_bitrix_delivery_and_reply(db,reply_case):
    from backend.account_lifecycle import revoke_account
    from backend.connectors.bitrix_delivery import claim
    from fastapi.testclient import TestClient
    case,url,client,fields,app=reply_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    job=claim(pool,service,t,i)
    assert job is not None
    assert revoke_account(pool,owner,t,account,uuid4())
    assert claim(pool,service,t,i) is None
    with TestClient(app) as tc:
        assert tc.post("/bitrix/handler",data=fields).status_code==403
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,lease_token FROM bitrix_delivery WHERE tenant_id=%s AND message_id=%s",(t,job[0][0])).fetchone()==("uncertain",None)
        assert conn.execute("SELECT count(*) FROM bitrix_reply WHERE tenant_id=%s",(t,)).fetchone()[0]==0

def test_revoke_crm_pending(db,delivery_case):
    from backend.account_lifecycle import revoke_account
    from backend.crm_binding import request_binding
    from backend.crm_sync import work_once
    from backend.connectors.crm import CRMClient
    import httpx
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("UPDATE conversation SET telegram_chat_type='private' WHERE tenant_id=%s AND id=%s",(t,conv))
        conn.execute("UPDATE message SET inbound_sender_id='123' WHERE tenant_id=%s AND id=%s",(t,mid))
    op,_=request_binding(pool,owner,t,i,account,conv,uuid4(),contact_fields={"name":"Actual"},entity_fields={"title":"Project"})
    assert revoke_account(pool,owner,t,account,uuid4())
    client=CRMClient(auth["domain"],auth["access_token"],["crm"],httpx.MockTransport(lambda req:pytest.fail("revoked CRM HTTP")))
    assert not work_once(pool,service,t,i,client)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,lease_token FROM crm_operation WHERE tenant_id=%s AND id=%s",(t,op)).fetchone()==("failed",None)


def test_browser_concurrent_logout_switch(db,delivery_case):
    from backend.browser_auth import anonymous,login,logout,switch,principal,AuthError
    from backend.provision_browser import provision
    from threading import Barrier
    case,_=delivery_case
    pool,t,foreign,owner,service,*_=case
    name="race-"+owner.hex
    with psycopg.connect(db[0]) as conn:
        provision(conn,owner,name,"long-test-password")
    with browser_login_pool(db) as browser:
        token,csrf=anonymous(browser)
        token,csrf=login(browser,token,csrf,name,"long-test-password","127.0.0.1",secrets.token_bytes(32))
        barrier=Barrier(2)
        def run(action):
            barrier.wait(timeout=10)
            try:
                action()
                return True
            except AuthError:
                return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            a=executor.submit(run,lambda:logout(browser,token,csrf))
            b=executor.submit(run,lambda:switch(browser,token,csrf,t))
            assert sorted([a.result(timeout=15),b.result(timeout=15)])==[False,True]
        with pytest.raises(AuthError):principal(browser,token)

def test_browser_throttle_concurrent_login(db):
    from backend.browser_auth import anonymous,login,AuthError
    from threading import Barrier
    import hmac
    name="missing-"+uuid4().hex
    pepper=secrets.token_bytes(32)
    with browser_login_pool(db) as browser:
        sessions=[anonymous(browser) for _ in range(6)]
        barrier=Barrier(6)
        def attempt(pair):
            barrier.wait(timeout=10)
            try:login(browser,*pair,name,"invalid-password","127.0.0.1",pepper)
            except AuthError as exc:return str(exc)
            pytest.fail("unknown login accepted")
        with ThreadPoolExecutor(max_workers=6) as executor:
            errors=list(executor.map(attempt,sessions))
        assert sum("Слишком" in e for e in errors)==1
        with psycopg.connect(db[0]) as conn:
            bucket=hmac.digest(pepper,("login:"+name).encode(),"sha256")
            assert conn.execute("SELECT failures FROM login_throttle WHERE bucket=%s",(bucket,)).fetchone()==(5,)


def test_browser_resolver_catalog_contract(db):
    with psycopg.connect(db[0]) as conn:
        for signature in ("browser_memberships(uuid)","cleanup_anonymous_sessions()"):
            row=conn.execute("""SELECT p.prosecdef,p.proconfig,r.rolname,
                has_function_privilege('gateway_browser_auth',p.oid,'EXECUTE'),
                has_function_privilege('gateway_runtime',p.oid,'EXECUTE'),
                EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a WHERE a.grantee=0 AND a.privilege_type='EXECUTE')
                FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=%s::regprocedure""",(signature,)).fetchone()
            assert row[0] and any(x.replace(" ","")=="search_path=pg_catalog,public" for x in row[1])
            assert row[2] not in ("gateway_browser_auth","gateway_runtime")
            assert row[3:] == (True,False,False)


@pytest.mark.parametrize("role,assigned", [("owner",False),("admin",False),("operator",True),("operator",False),("auditor",False),("service",False)])
def test_real_browser_mutation_roles(db,delivery_case,role,assigned):
    from backend.provision_browser import provision
    from backend.main import create_app
    from fastapi.testclient import TestClient
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    actor=uuid4()
    name="matrix-"+actor.hex
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO app_user(id,active) VALUES (%s,true)",(actor,))
        conn.execute("INSERT INTO membership(tenant_id,user_id,role,active) VALUES (%s,%s,%s,true)",(t,actor,role))
        if assigned:conn.execute("INSERT INTO membership_account(tenant_id,user_id,account_id) VALUES (%s,%s,%s)",(t,actor,account))
        if role=="service":
            with pytest.raises(ValueError):provision(conn,actor,name,"long-test-password")
            return
        provision(conn,actor,name,"long-test-password")
    with browser_login_pool(db) as browser:
        app=create_app(browser_config=(browser,pool,"https://testserver",secrets.token_bytes(32)))
        with TestClient(app,base_url="https://testserver") as client:
            assert client.get("/login").status_code==200
            csrf=client.cookies.get("__Host-gateway_csrf")
            assert client.post("/session/login",data={"login":name,"password":"long-test-password","csrf":csrf},headers={"Origin":"https://testserver"},follow_redirects=False).status_code==303
            headers={"Origin":"https://testserver","X-CSRF-Token":client.cookies.get("__Host-gateway_csrf")}
            def post(path,data):return client.post("/api/v1/ui/"+path,json=data,headers=headers)
            allowed=role in ("owner","admin") or assigned
            ai_allowed=allowed or role=="auditor"
            assert client.get("/api/v1/ui/ai/"+str(account)+"/drafts").status_code==(200 if ai_allowed else 403)
            if role=="operator":
                assert client.get("/api/v1/ui/ai/"+str(uuid4())+"/drafts").status_code==403
            for op,data in (("approve",{"body_hash":"0"*64,"request_key":str(uuid4())}),("reject",{"body_hash":"0"*64,"request_key":str(uuid4())}),("edit",{"body":"test"}),("handoff",{"enabled":"true"}),("opt-out",{"enabled":"true"})):
                assert post("ai/"+str(account)+"/"+str(uuid4())+"/"+op,data).status_code==(409 if allowed else 403)
            response=post("dialogs/"+str(conv)+"/messages",{"body":"matrix reply","request_key":str(uuid4())})
            assert response.status_code==(202 if allowed else 403 if role=="auditor" else 404)
            assert post("dialogs/"+str(uuid4())+"/messages",{"body":"foreign","request_key":str(uuid4())}).status_code==(403 if role=="auditor" else 404)
            with tenant_transaction(pool,t) as conn:
                before_replay=conn.execute("SELECT to_jsonb(o) FROM outbox o WHERE tenant_id=%s ORDER BY message_id",(t,)).fetchall()
            assert post("queues/outbox/"+str(mid)+"/replay-preview",{}).status_code==(409 if role in ("owner","admin") else 403)
            assert post("queues/outbox/"+str(mid)+"/replay",{"confirmation":"invalid","request_key":str(uuid4()),"reason_code":"retry"}).status_code==(409 if role in ("owner","admin") else 403)
            with tenant_transaction(pool,t) as conn:
                assert conn.execute("SELECT to_jsonb(o) FROM outbox o WHERE tenant_id=%s ORDER BY message_id",(t,)).fetchall()==before_replay
            assert post("accounts/telegram",{"token":"invalid","request_key":str(uuid4())}).status_code==(503 if role in ("owner","admin") else 403)
            assert post("accounts/"+str(account)+"/revoke",{"confirmation":"revoke","request_key":str(uuid4())}).status_code==(200 if role in ("owner","admin") else 403)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM message WHERE tenant_id=%s AND direction='outbound'",(t,)).fetchone()[0]==int(allowed)


@pytest.mark.parametrize('http_status,expected',[(200,'accepted'),(400,'failed'),(401,'failed'),(403,'failed'),(429,'uncertain'),(500,'uncertain'),(503,'uncertain'),(None,'uncertain')])
def test_max_roundtrip(db,http_status,expected):
    import hashlib
    import httpx
    from backend.credentials import Keyring,store
    from backend.connectors.max import MaxClient
    from backend.connectors.max_ingress import ingest,materialize_max
    from backend.connectors.max_worker import work_max_once
    from backend.auth import reactive_reply
    from backend.queue import claim
    from backend.account_lifecycle import revoke_account
    from fastapi import HTTPException
    t,account,owner,opaque=[uuid4() for _ in range(4)]
    secret=secrets.token_urlsafe(32)
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'MAX test')",(t,))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'max','99')",(t,account))
    service=service_identity(db,t)
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO max_installation(opaque_id,tenant_id,account_id,service_user_id,secret_hash,bot_id) VALUES (%s,%s,%s,%s,%s,99)",(opaque,t,account,service,hashlib.sha256(secret.encode()).digest()))
    ring=Keyring({1:secrets.token_bytes(32)},1)
    payload={"update_type":"message_created","message":{"body":{"mid":"mid.in","text":"hello"},"sender":{"user_id":12,"is_bot":False},"recipient":{"chat_id":34},"timestamp":1700000000000}}
    with ConnectionPool(db[1],min_size=2,max_size=4) as pool:
        store(pool,owner,t,account,"max",ring,b"test-token")
        barrier=Barrier(2)
        def receive():
            barrier.wait(timeout=10)
            return ingest(pool,opaque,secret,payload)
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures=[ex.submit(receive) for _ in range(2)]
            assert sorted(f.result(timeout=20) for f in futures)==["accepted","duplicate"]
        with tenant_transaction(pool,t) as conn:
            event=conn.execute("SELECT id FROM inbox_event WHERE tenant_id=%s AND account_id=%s",(t,account)).fetchone()[0]
        mid=materialize_max(pool,service,t,event)
        assert mid and materialize_max(pool,service,t,event) is None
        with tenant_transaction(pool,t) as conn:
            conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
            assert conn.execute("SELECT count(*) FROM bitrix_delivery WHERE tenant_id=%s",(t,)).fetchone()==(0,)
        reply,created=reactive_reply(pool,owner,t,account,conv,"reply",uuid4())
        assert created and claim(pool,service,t) is None and claim(pool,service,t,telegram_only=True) is None
        calls=[]
        def handler(req):
            calls.append(req.url.host)
            if http_status is None:raise httpx.ReadTimeout("mock timeout")
            return httpx.Response(http_status,json={"message":{"body":{"mid":"mid.out"}}})
        client=MaxClient(httpx.MockTransport(handler))
        assert work_max_once(pool,service,t,ring,client)
        assert not work_max_once(pool,service,t,ring,client)
        assert calls==["platform-api2.max.ru"]
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT status,provider_message_id FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==(expected,"mid.out" if expected=="accepted" else None)
        payload["message"]["body"]["text"]="changed"
        assert ingest(pool,opaque,secret,payload)=="conflict"
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*) FROM max_conflict WHERE tenant_id=%s",(t,)).fetchone()==(1,)
        assert revoke_account(pool,owner,t,account,uuid4())
        with pytest.raises(HTTPException) as exc:ingest(pool,opaque,secret,payload)
        assert exc.value.status_code==404


def test_max_provision_atomic(db):
    from backend.max_provision import provision
    from backend.credentials import Keyring,load
    t,foreign,owner=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'MAX provision'),(%s,'foreign')",(t,foreign))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
    service=service_identity(db,t)
    outsider=service_identity(db,foreign)
    ring=Keyring({1:secrets.token_bytes(32)},1)
    secret=secrets.token_urlsafe(32)
    with psycopg.connect(db[0]) as conn:
        with pytest.raises(ValueError):
            provision(conn,t,owner,outsider,99,b"test-token",secret,ring)
        account,opaque=provision(conn,t,owner,service,99,b"test-token",secret,ring)
        with pytest.raises(psycopg.errors.UniqueViolation):
            provision(conn,t,owner,service,99,b"other-token",secret,ring)
        for table in ("channel_account","encrypted_credential","max_installation"):
            assert conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s",(t,)).fetchone()==(1,)
        with pytest.raises(RuntimeError):
            with conn.transaction():
                provision(conn,t,owner,service,100,b"rollback-token",secret,ring)
                raise RuntimeError("rollback probe")
        assert conn.execute("SELECT count(*) FROM channel_account WHERE tenant_id=%s",(t,)).fetchone()==(1,)
    with ConnectionPool(db[1],min_size=1,max_size=2) as pool:
        assert load(pool,service,t,account,"max",ring)==b"test-token"
        from backend.auth import AccessDenied
        with pytest.raises(AccessDenied):
            load(pool,outsider,t,account,"max",ring)
        with tenant_transaction(pool,foreign) as conn:
            assert conn.execute("SELECT count(*) FROM encrypted_credential WHERE account_id=%s",(account,)).fetchone()==(0,)


def test_max_concurrent_claim_finish(db):
    from backend.queue import claim,finish
    t,account,chat=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'MAX race')",(t,))
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'max','101')",(t,account))
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'123')",(t,account,chat))
        for _ in range(3):
            mid=uuid4()
            conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'outbound',%s,'reply')",(t,account,chat,mid,str(mid)))
            conn.execute("INSERT INTO outbox(tenant_id,message_id) VALUES (%s,%s)",(t,mid))
    service=service_identity(db,t)
    with ConnectionPool(db[1],min_size=4,max_size=4) as pool:
        barrier=Barrier(4)
        def run():
            barrier.wait(timeout=10)
            return claim(pool,service,t,max_only=True)
        with ThreadPoolExecutor(max_workers=4) as ex:
            jobs=[j for j in ex.map(lambda _:run(),range(4)) if j]
        assert 1<=len(jobs)<=2
        assert len({j[0] for j in jobs})==len(jobs)
        barrier=Barrier(2)
        def complete():
            barrier.wait(timeout=10)
            return finish(pool,service,t,jobs[0],"accepted",provider_message_id="mid.race")
        with ThreadPoolExecutor(max_workers=2) as ex:
            assert sorted(ex.map(lambda _:complete(),range(2)))==[False,True]
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND status='accepted'",(t,)).fetchone()==(1,)
            assert conn.execute("SELECT count(*) FROM delivery_attempt WHERE tenant_id=%s AND status='accepted'",(t,)).fetchone()==(1,)
            assert conn.execute("SELECT sum(attempts) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==(len(jobs),)


def test_ai_budget_draft_only(db):
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_boundary import read_tool,SAFE_DRAFT
    t,account,chat,owner=uuid4(),uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'AI test')",(t,))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram','123')",(t,account))
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'123')",(t,account,chat))
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    with ConnectionPool(db[1],min_size=1,max_size=2) as pool:
        key=uuid4()
        run,created=start_run(pool,owner,t,account,chat,key)
        assert created
        assert start_run(pool,owner,t,account,chat,key)==(run,False)
        with pytest.raises(AgentDenied):start_run(pool,owner,t,account,chat,uuid4())
        for _ in range(6):
            assert read_tool(pool,owner,t,account,run,"current_conversation",{})=={"message_count":0}
        with pytest.raises(AgentDenied):read_tool(pool,owner,t,account,run,"current_conversation",{})
        assert mock_draft(pool,owner,t,account,run,MockProvider())
        with pytest.raises(AgentDenied):mock_draft(pool,owner,t,account,run,MockProvider())
        for _ in range(10):
            rid,_=start_run(pool,owner,t,account,chat,uuid4())
            mock_draft(pool,owner,t,account,rid,MockProvider())
        with pytest.raises(AgentDenied):start_run(pool,owner,t,account,chat,uuid4())
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT reserved_tokens FROM ai_daily_budget WHERE tenant_id=%s",(t,)).fetchone()==(99000,)
            assert conn.execute("SELECT count(*) FROM ai_draft WHERE tenant_id=%s",(t,)).fetchone()==(11,)
            assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==(0,)

        from backend.ai_review import review
        with tenant_transaction(pool,t) as conn:
            draft,digest=conn.execute("SELECT id,body_hash FROM ai_draft WHERE tenant_id=%s LIMIT 1",(t,)).fetchone()
        approval=uuid4()
        with pytest.raises(AgentDenied):review(pool,owner,t,account,draft,"0"*64,approval,"approved")
        mid,created=review(pool,owner,t,account,draft,digest,approval,"approved")
        assert created and mid
        assert review(pool,owner,t,account,draft,digest,approval,"approved")== (mid,False)
        with pytest.raises(AgentDenied):review(pool,owner,t,account,draft,digest,approval,"rejected")
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==(1,)

        from backend.ai_review import edit_draft,set_control
        with tenant_transaction(pool,t) as conn:
            draft,digest=conn.execute("""SELECT d.id,d.body_hash FROM ai_draft d LEFT JOIN ai_review v ON v.tenant_id=d.tenant_id AND v.draft_id=d.id WHERE d.tenant_id=%s AND v.draft_id IS NULL LIMIT 1""",(t,)).fetchone()
        new,new_digest=edit_draft(pool,owner,t,account,draft,"Edited human reply")
        with pytest.raises(AgentDenied):review(pool,owner,t,account,draft,digest,uuid4(),"approved")
        for flag in ("opt_out","handoff"):
            set_control(pool,owner,t,account,chat,**{flag:True})
            with pytest.raises(AgentDenied):review(pool,owner,t,account,new,new_digest,uuid4(),"approved")
            set_control(pool,owner,t,account,chat,**{flag:False})
        assert review(pool,owner,t,account,new,new_digest,uuid4(),"approved")[1]
        with pytest.raises(AgentDenied):edit_draft(pool,owner,t,account,new,"Another edit")
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==(2,)


def test_ai_review_http(db,delivery_case):
    from backend.provision_browser import provision
    from backend.main import create_app
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from fastapi.testclient import TestClient
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    name="ai-"+owner.hex
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        provision(conn,owner,name,"long-test-password")
    other_t,other_user,other_account,other_conv=uuid4(),uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'Foreign AI')",(other_t,))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(other_user,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(other_t,other_user))
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram','987')",(other_t,other_account))
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'987')",(other_t,other_account,other_conv))
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(other_t,))
    other_run,_=start_run(pool,other_user,other_t,other_account,other_conv,uuid4())
    other_draft=mock_draft(pool,other_user,other_t,other_account,other_run,MockProvider())
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        before=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]
    with browser_login_pool(db) as browser:
        app=create_app(browser_config=(browser,pool,"https://testserver",secrets.token_bytes(32)))
        with TestClient(app,base_url="https://testserver") as client:
            assert client.get("/login").status_code==200
            assert client.post("/session/login",data={"login":name,"password":"long-test-password","csrf":client.cookies.get("__Host-gateway_csrf")},headers={"Origin":"https://testserver"},follow_redirects=False).status_code==303
            for name in ("__Host-gateway_session","__Host-gateway_csrf"):
                cookie=next(c for c in client.cookies.jar if c.name==name)
                assert cookie.secure and cookie.path=="/" and not cookie.domain_specified
                assert cookie.get_nonstandard_attr("SameSite").lower()=="strict"
                if name=="__Host-gateway_session":assert cookie.has_nonstandard_attr("HttpOnly")
            csrf=client.cookies.get("__Host-gateway_csrf")
            headers={"Origin":"https://testserver","X-CSRF-Token":csrf}
            foreign_base="/api/v1/ui/ai/"+str(other_account)+"/"
            response=client.get(foreign_base+"drafts")
            assert response.status_code in (200,403)
            assert str(other_draft) not in response.text
            for op,obj,data in (("approve",other_draft,{"body_hash":"0"*64,"request_key":str(uuid4())}),("reject",other_draft,{"body_hash":"0"*64,"request_key":str(uuid4())}),("edit",other_draft,{"body":"foreign edit"}),("handoff",other_conv,{"enabled":"true"}),("opt-out",other_conv,{"enabled":"true"})):
                assert client.post(foreign_base+str(obj)+"/"+op,json=data,headers=headers).status_code in (403,409)
            with tenant_transaction(pool,other_t) as conn:
                assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s",(other_t,)).fetchone()==(0,)
                assert conn.execute("SELECT count(*) FROM ai_draft WHERE tenant_id=%s",(other_t,)).fetchone()==(1,)
                assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(other_t,)).fetchone()==(0,)
                assert conn.execute("SELECT opted_out,handed_off FROM ai_conversation_control WHERE tenant_id=%s",(other_t,)).fetchone()==(False,False)
            base="/ui/ai/"+str(account)+"/"
            assert client.get("/ui/ai?account="+str(account)).status_code==200
            assert str(draft) in client.get("/ui/ai?account="+str(account)).text
            data={"body_hash":digest,"request_key":str(uuid4())}
            path=base+str(draft)+"/approve"
            assert client.post(path,data={**data,"csrf":csrf},headers={"Origin":"https://evil.invalid"}).status_code==403
            assert client.post(path,data={**data,"csrf":"wrong"},headers=headers).status_code==403
            for op in ("handoff","opt-out"):
                assert client.post(base+str(conv)+"/"+op,data={"enabled":"true","csrf":csrf},headers=headers,follow_redirects=False).status_code==303
                assert client.post(path,data={**data,"csrf":csrf},headers=headers).status_code==409
                assert client.post(base+str(conv)+"/"+op,data={"enabled":"false","csrf":csrf},headers=headers,follow_redirects=False).status_code==303
            with tenant_transaction(pool,t) as conn:
                assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]==before
            assert client.post(path,data={**data,"csrf":csrf},headers=headers,follow_redirects=False).status_code==303
            assert client.post("/api/v1"+path,json=data,headers=headers).status_code==200
            assert client.post("/api/v1"+base+str(draft)+"/reject",json=data,headers=headers).status_code==409
            run2,_=start_run(pool,owner,t,account,conv,uuid4())
            draft2=mock_draft(pool,owner,t,account,run2,MockProvider())
            assert client.post("/api/v1"+base+str(draft2)+"/edit",json={"body":"edited synthetic reply"},headers=headers).status_code==201
            with tenant_transaction(pool,t) as conn:
                edited,edited_hash=conn.execute("SELECT id,body_hash FROM ai_draft WHERE tenant_id=%s AND run_id=%s AND version=2",(t,run2)).fetchone()
                old_hash=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft2)).fetchone()[0]
            assert client.post("/api/v1"+base+str(draft2)+"/approve",json={"body_hash":old_hash,"request_key":str(uuid4())},headers=headers).status_code==409
            reject_data={"body_hash":edited_hash,"request_key":str(uuid4())}
            assert client.post("/api/v1"+base+str(edited)+"/reject",json=reject_data,headers=headers).status_code==200
            assert client.post("/api/v1"+base+str(edited)+"/reject",json=reject_data,headers=headers).status_code==200
            assert client.post("/api/v1"+base+str(edited)+"/approve",json={"body_hash":edited_hash,"request_key":str(uuid4())},headers=headers).status_code==409
            with tenant_transaction(pool,t) as conn:
                assert conn.execute("SELECT decision,message_id FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,edited)).fetchone()==("rejected",None)

    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]==before+1


def test_browser_perimeter_spoofing(db,delivery_case):
    from backend.main import create_app
    from fastapi.testclient import TestClient
    case,_=delivery_case
    pool=case[0]
    with browser_login_pool(db) as browser:
        app=create_app(browser_config=(browser,pool,"https://testserver",secrets.token_bytes(32)))
        with TestClient(app,base_url="https://testserver") as client:
            assert client.get("/login",headers={"Host":"evil.invalid","X-Forwarded-Host":"testserver"}).status_code==400
            assert client.get("/login").status_code==200
            csrf=client.cookies.get("__Host-gateway_csrf")
            response=client.post("/session/login",data={"login":"missing","password":"invalid","csrf":csrf},headers={"Origin":"https://evil.invalid","Forwarded":"host=testserver;proto=https","X-Forwarded-Host":"testserver","X-Forwarded-Proto":"https"})
            assert response.status_code==403
            assert client.cookies.get("__Host-gateway_csrf")==csrf


def test_browser_http_logout_switch_race(db,delivery_case):
    from backend.provision_browser import provision
    from backend.main import create_app
    from fastapi.testclient import TestClient
    from threading import Barrier
    case,_=delivery_case
    pool,t,foreign,owner,*_=case
    name="http-race-"+owner.hex
    with psycopg.connect(db[0]) as conn:
        provision(conn,owner,name,"long-test-password")
    with browser_login_pool(db) as browser:
        app=create_app(browser_config=(browser,pool,"https://testserver",secrets.token_bytes(32)))
        with TestClient(app,base_url="https://testserver") as client:
            client.get("/login")
            assert client.post("/session/login",data={"login":name,"password":"long-test-password","csrf":client.cookies.get("__Host-gateway_csrf")},headers={"Origin":"https://testserver"},follow_redirects=False).status_code==303
            token=client.cookies.get("__Host-gateway_session")
            csrf=client.cookies.get("__Host-gateway_csrf")
        headers={"Origin":"https://testserver","Cookie":"__Host-gateway_session="+token+"; __Host-gateway_csrf="+csrf}
        barrier=Barrier(2)
        def request(path,data):
            with TestClient(app,base_url="https://testserver") as client:
                barrier.wait(timeout=10)
                return client.post(path,data=data,headers=headers,follow_redirects=False).status_code
        with ThreadPoolExecutor(max_workers=2) as ex:
            a=ex.submit(request,"/session/logout",{"csrf":csrf})
            b=ex.submit(request,"/session/tenant",{"csrf":csrf,"tenant_id":str(t)})
            assert sorted([a.result(timeout=20),b.result(timeout=20)])==[303,403]
        with TestClient(app,base_url="https://testserver") as client:
            response=client.get("/ui",headers=headers,follow_redirects=False)
            assert response.status_code==303 and response.headers["location"]=="/login"


def test_max_actual_http_rate(db):
    import time
    import httpx
    from threading import Lock
    from backend.credentials import Keyring,store
    from backend.auth import reactive_reply
    from backend.connectors.max import MaxClient
    from backend.connectors.max_worker import work_max_once
    t,account,owner=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'MAX rate')",(t,))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'max','99')",(t,account))
        chats=[uuid4() for _ in range(32)]
        for n,chat in enumerate(chats,1):
            conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,account,chat,str(n)))
    service=service_identity(db,t)
    ring=Keyring({1:secrets.token_bytes(32)},1)
    starts=[]
    guard=Lock()
    def handler(req):
        with guard:
            starts.append((time.monotonic_ns(),req.url.params["chat_id"]))
            n=len(starts)
        assert req.url.host=="platform-api2.max.ru"
        return httpx.Response(200,json={"message":{"body":{"mid":"rate."+str(n)}}})
    client=MaxClient(httpx.MockTransport(handler))
    with ConnectionPool(db[1],min_size=2,max_size=8) as pool:
        store(pool,owner,t,account,"max",ring,b"test-token")
        for chat in chats+[chats[0]]*3:
            reactive_reply(pool,owner,t,account,chat,"rate test",uuid4())
        deadline=time.monotonic()+90
        def drain():
            while time.monotonic()<deadline:
                work_max_once(pool,service,t,ring,client)
                with tenant_transaction(pool,t) as conn:
                    remaining=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND status IN ('pending','processing')",(t,)).fetchone()[0]
                if not remaining:return
                time.sleep(.05)
            pytest.fail("MAX drain deadline")
        with ThreadPoolExecutor(max_workers=4) as ex:
            futures=[ex.submit(drain) for _ in range(4)]
            for future in futures:future.result(timeout=100)
        with tenant_transaction(pool,t) as conn:
            assert conn.execute("SELECT count(*),count(DISTINCT provider_message_id),max(attempts) FROM outbox WHERE tenant_id=%s AND status='accepted'",(t,)).fetchone()==(35,35,1)
    assert len(starts)==35
    for stamp,chat in starts:
        window=[c for ts,c in starts if stamp<=ts<stamp+1_000_000_000]
        assert len(window)<=30
        assert window.count(chat)<=2


def test_ai_context_and_control_fences(db,delivery_case,monkeypatch):
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_boundary import read_tool
    from backend.ai_review import review,set_control,edit_draft
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    for flag in ("opt_out","handoff"):
        set_control(pool,owner,t,account,conv,**{flag:True})
        with pytest.raises(AgentDenied):read_tool(pool,owner,t,account,run,"current_conversation",{})
        set_control(pool,owner,t,account,conv,**{flag:False})
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT tool_calls FROM ai_run WHERE tenant_id=%s AND id=%s",(t,run)).fetchone()==(0,)
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with pytest.raises(AgentDenied):edit_draft(pool,owner,t,account,draft,"bad\x00text")
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        before=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()
        conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound',%s,'new context')",(t,account,conv,uuid4(),str(uuid4())))
    with pytest.raises(AgentDenied):review(pool,owner,t,account,draft,digest,uuid4(),"approved")
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==before
        assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s",(t,)).fetchone()==(0,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with tenant_transaction(pool,t) as conn:
            conn.execute("UPDATE ai_policy SET enabled=false WHERE tenant_id=%s",(t,))
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    monkeypatch.setattr(MockProvider,"draft",lambda self:{"action":"handoff","body":None})
    assert mock_draft(pool,owner,t,account,run,MockProvider()) is None
    with pytest.raises(AgentDenied):start_run(pool,owner,t,account,conv,uuid4())
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT handed_off FROM ai_conversation_control WHERE tenant_id=%s AND account_id=%s AND conversation_id=%s",(t,account,conv)).fetchone()==(True,)


def test_credential_privacy_canary(db,delivery_case,caplog):
    from backend.credentials import store,load,Keyring,CredentialError
    from backend.audit import read
    case,_=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    marker="SECRET-CANARY-"+uuid4().hex
    store(pool,owner,t,account,"telegram",ring,marker.encode())
    assert load(pool,service,t,account,"telegram",ring)==marker.encode()
    wrong=Keyring({ring.current:secrets.token_bytes(32)},ring.current)
    with pytest.raises(CredentialError) as err:
        load(pool,service,t,account,"telegram",wrong)
    with tenant_transaction(pool,t) as conn:
        row=conn.execute("SELECT nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s AND account_id=%s",(t,account)).fetchone()
        assert marker.encode() not in bytes(row[0])+bytes(row[1])
    assert marker not in str(err.value)
    assert marker not in repr(read(pool,owner,t))
    assert marker not in caplog.text


def _max_dispatch_process(dsn,tenant,account,barrier,results):
    import time
    from backend.connectors.max_worker import dispatch_boundary
    with ConnectionPool(dsn,min_size=1,max_size=2) as pool:
        barrier.wait(timeout=30)
        for _ in range(3):
            with dispatch_boundary(pool,tenant,account):
                results.put(time.monotonic_ns())


def test_max_dispatch_multiprocess(db):
    """Independent processes and PG sessions; dispatch boundary only."""
    import multiprocessing
    ctx=multiprocessing.get_context("spawn")
    barrier=ctx.Barrier(3)
    results=ctx.Queue()
    tenant,account=uuid4(),uuid4()
    workers=[ctx.Process(target=_max_dispatch_process,args=(db[1],tenant,account,barrier,results)) for _ in range(3)]
    try:
        for worker in workers:worker.start()
        stamps=sorted(results.get(timeout=60) for _ in range(9))
        for worker in workers:
            worker.join(timeout=15)
            assert worker.exitcode==0
        for stamp in stamps:
            assert sum(stamp<=x<stamp+1_000_000_000 for x in stamps)<=2
    finally:
        for worker in workers:
            if worker.is_alive():worker.terminate()
            if worker.pid is not None:worker.join(timeout=10)
        results.close()


def _max_http_process(admin_dsn,runtime_dsn,tenant,account,service,keyring,barrier,results,delay):
    import time, traceback, uuid
    import httpx, psycopg
    from psycopg_pool import ConnectionPool
    from backend.connectors.max import MaxClient
    from backend.connectors.max_worker import work_max_once
    import backend.connectors.max_worker as max_worker
    observed=[]
    try:
        original_load=max_worker.load
        def slow_load(*args,**kwargs):
            # Deliberate pre-dispatch delay: workers ready to send at the same moment
            # must still be paced at the actual mock HTTP invocation.
            time.sleep(delay)
            return original_load(*args,**kwargs)
        max_worker.load=slow_load
        def handler(req):
            observed.append((time.monotonic_ns(),req.url.params["chat_id"]))
            assert req.url.host=="platform-api2.max.ru"
            return httpx.Response(200,json={"message":{"body":{"mid":"mp."+uuid.uuid4().hex}}})
        client=MaxClient(httpx.MockTransport(handler))
        with ConnectionPool(runtime_dsn,min_size=2,max_size=4) as pool, \
                psycopg.connect(admin_dsn,autocommit=True) as admin:
            barrier.wait(timeout=60)
            deadline=time.monotonic()+150
            while time.monotonic()<deadline:
                did=work_max_once(pool,service,tenant,keyring,client)
                remaining=admin.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND status IN ('pending','processing')",(tenant,)).fetchone()[0]
                if not remaining:break
                if not did:time.sleep(0.02)
            else:raise RuntimeError("MAX drain deadline")
        results.put(("ok",observed))
    except BaseException:
        results.put(("error",traceback.format_exc()))


def test_max_actual_http_multiprocess(db):
    """Four independent OS processes drive work_max_once against a mock transport."""
    import multiprocessing
    from backend.credentials import Keyring,store
    from backend.auth import reactive_reply
    t,account,owner=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'MAX multiprocess rate')",(t,))
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(owner,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(t,owner))
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'max','98')",(t,account))
        chats=[uuid4() for _ in range(32)]
        for n,chat in enumerate(chats,1):
            conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,account,chat,str(1000000000+n)))
    service=service_identity(db,t)
    ring=Keyring({1:secrets.token_bytes(32)},1)
    with ConnectionPool(db[1],min_size=2,max_size=8) as pool:
        store(pool,owner,t,account,"max",ring,b"test-token")
        for chat in chats+[chats[0]]*3:
            reactive_reply(pool,owner,t,account,chat,"multiprocess rate test",uuid4())
    ctx=multiprocessing.get_context("spawn")
    barrier=ctx.Barrier(4)
    results=ctx.Queue()
    delays=[0.0,0.15,0.35,0.45]
    workers=[ctx.Process(target=_max_http_process,args=(db[0],db[1],t,account,service,ring,barrier,results,delays[i])) for i in range(4)]
    starts=[]
    try:
        for worker in workers:worker.start()
        for _ in workers:
            kind,payload=results.get(timeout=180)
            assert kind=="ok",payload
            starts.extend(payload)
        for worker in workers:
            worker.join(timeout=30)
            assert worker.exitcode==0
    finally:
        for worker in workers:
            if worker.is_alive():worker.terminate()
            if worker.pid is not None:worker.join(timeout=10)
        results.close()
    assert len(starts)==35
    for stamp,chat in starts:
        window=[c for ts,c in starts if stamp<=ts<stamp+1_000_000_000]
        assert len(window)<=30
        assert window.count(chat)<=2
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*),count(DISTINCT provider_message_id),max(attempts) FROM outbox WHERE tenant_id=%s AND status='accepted'",(t,)).fetchone()==(35,35,1)


def test_ai_global_account_kill_switches(db,delivery_case):
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_boundary import read_tool
    from backend.ai_review import review,edit_draft
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    try:
        with psycopg.connect(db[0]) as conn:
            conn.execute("UPDATE ai_global_control SET enabled=false")
        with pytest.raises(AgentDenied):read_tool(pool,owner,t,account,run,"current_conversation",{})
        with pytest.raises(AgentDenied):mock_draft(pool,owner,t,account,run,MockProvider())
    finally:
        with psycopg.connect(db[0]) as conn:conn.execute("UPDATE ai_global_control SET enabled=true")
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with psycopg.connect(db[0]) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        conn.execute("INSERT INTO ai_account_control VALUES (%s,%s,false)",(t,account))
        before=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()
    with pytest.raises(AgentDenied):start_run(pool,owner,t,account,conv,uuid4())
    with pytest.raises(AgentDenied):edit_draft(pool,owner,t,account,draft,"edited")
    with pytest.raises(AgentDenied):review(pool,owner,t,account,draft,digest,uuid4(),"approved")
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==before
        assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s",(t,)).fetchone()==(0,)
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action IN ('ai.start','ai.draft') AND result='success'",(t,)).fetchone()==(2,)
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action IN ('ai.start','ai.draft') AND result='denied'",(t,)).fetchone()==(2,)
    with tenant_transaction(pool,t) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE ai_global_control SET enabled=true")


def test_ai_concurrent_review_single_decision(db,delivery_case):
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_review import review
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        before=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    barrier=Barrier(2)
    def decide(decision):
        barrier.wait(timeout=10)
        try:
            review(pool,owner,t,account,draft,digest,uuid4(),decision)
            return decision
        except AgentDenied:return "denied"
    with ThreadPoolExecutor(max_workers=2) as ex:
        a=ex.submit(decide,"approved")
        b=ex.submit(decide,"rejected")
        outcomes=[a.result(timeout=20),b.result(timeout=20)]
    assert outcomes.count("denied")==1
    winner=next(x for x in outcomes if x!="denied")
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT decision FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,draft)).fetchall()==[(winner,)]
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]==before+int(winner=="approved")
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action='ai.review' AND target_id=%s AND result='success'",(t,draft)).fetchone()==(1,)
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action='ai.review' AND target_id=%s AND result='denied'",(t,draft)).fetchone()==(1,)


def test_ai_pending_reply_cancel_on_opt_out(db,delivery_case):
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from backend.ai_review import review,set_control
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    reply,created=review(pool,owner,t,account,draft,digest,uuid4(),"approved")
    assert created
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==("pending",)
    assert set_control(pool,owner,t,account,conv,opt_out=True)
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status,last_error FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==("failed","ai conversation blocked")
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action='queue.process' AND target_id=%s",(t,reply)).fetchone()==(1,)
    assert set_control(pool,owner,t,account,conv,opt_out=False)
    with tenant_transaction(pool,t) as conn:
        assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==("failed",)


def test_ai_concurrent_ingress_blocks_stale_approval(db,delivery_case):
    """An uncommitted inbound message holds the conversation lock and bumps the revision."""
    import time
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_review import review
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        before=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    inbound=psycopg.connect(db[0])
    try:
        inbound.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound',%s,'racing context')",
            (t,account,conv,uuid4(),str(uuid4())))
        def approve():
            try:return ("approved",review(pool,owner,t,account,draft,digest,uuid4(),"approved")[0])
            except AgentDenied as exc:return ("denied",str(exc))
        with ThreadPoolExecutor(max_workers=1) as ex:
            future=ex.submit(approve)
            time.sleep(0.5)
            assert not future.done(),"approval must wait for the uncommitted conversation revision"
            inbound.commit()
            outcome=future.result(timeout=20)
        assert outcome==("denied","stale conversation context"),outcome
    finally:
        inbound.close()
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,draft)).fetchone()==(0,)
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]==before
        assert conn.execute("SELECT inbound_revision FROM conversation WHERE tenant_id=%s AND id=%s",(t,conv)).fetchone()[0]>=1


def test_ai_concurrent_approve_vs_revoke(db,delivery_case):
    """Approval and account revoke race: approved replies must never remain pending."""
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_review import review
    from backend.account_lifecycle import revoke_account
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    outcomes=[]
    for n in range(6):
        with psycopg.connect(db[0]) as conn:
            account=uuid4()
            conv=uuid4()
            conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram',%s)",(t,account,uuid4().hex))
            conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,account,conv,uuid4().hex))
        run,_=start_run(pool,owner,t,account,conv,uuid4())
        draft=mock_draft(pool,owner,t,account,run,MockProvider())
        with tenant_transaction(pool,t) as conn:
            digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        barrier=Barrier(2)
        def approve():
            barrier.wait(timeout=10)
            try:return ("approved",review(pool,owner,t,account,draft,digest,uuid4(),"approved")[0])
            except AgentDenied as exc:return ("denied",str(exc))
        def revoke():
            barrier.wait(timeout=10)
            try:return ("revoked",revoke_account(pool,owner,t,account,uuid4()))
            except Exception as exc:return ("error",repr(exc))
        with ThreadPoolExecutor(max_workers=2) as ex:
            a=ex.submit(approve)
            r=ex.submit(revoke)
            approval,revocation=a.result(timeout=30),r.result(timeout=30)
        assert approval[0] in ("approved","denied"),approval
        assert revocation==("revoked",True),revocation
        outcomes.append(approval[0])
        with psycopg.connect(db[0]) as conn:
            reviews=conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,draft)).fetchone()[0]
            if approval[0]=="approved":
                assert reviews==1
                status=conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,approval[1])).fetchone()
                assert status in (("failed",),("uncertain",)),(approval,status)
            else:
                assert reviews==0
                assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND message_id IN (SELECT message_id FROM ai_review WHERE tenant_id=%s AND message_id IS NOT NULL AND draft_id=%s)",(t,t,draft)).fetchone()==(0,)
                assert approval[1]=="draft unavailable" or approval[1]=="agent disabled",approval


def test_ai_approve_inflight_revoke_cancels_pending(db,delivery_case):
    """Review holds account share lock, then waits on the review advisory lock; revoke waits on the row."""
    import time
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from backend.ai_review import review
    from backend.account_lifecycle import revoke_account
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    holder=psycopg.connect(db[0])
    try:
        holder.execute("SELECT pg_advisory_xact_lock(718202609,hashtext(%s))",(str(t),))
        def approve():
            try:return ("approved",review(pool,owner,t,account,draft,digest,uuid4(),"approved")[0])
            except Exception as exc:return ("error",repr(exc))
        def revoke():
            try:return ("revoked",revoke_account(pool,owner,t,account,uuid4()))
            except Exception as exc:return ("error",repr(exc))
        with ThreadPoolExecutor(max_workers=2) as ex:
            a=ex.submit(approve)
            time.sleep(0.4)
            assert not a.done(),"review must block on the held review advisory lock"
            r=ex.submit(revoke)
            time.sleep(0.4)
            assert not r.done(),"revoke must wait for the account row share lock held by review"
            holder.commit()
            approval=a.result(timeout=30)
            revocation=r.result(timeout=30)
        assert approval[0]=="approved",approval
        assert revocation==("revoked",True),revocation
        with psycopg.connect(db[0]) as conn:
            assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,approval[1])).fetchone()==("failed",)
            assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action='queue.process' AND target_id=%s AND result='failed'",(t,approval[1])).fetchone()==(1,)
    finally:
        holder.close()


def test_ai_concurrent_approve_vs_opt_out(db,delivery_case):
    """Opt-out racing approval: the winner is linearizable and no approved reply stays pending."""
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_review import review,set_control
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    outcomes=[]
    for n in range(6):
        with psycopg.connect(db[0]) as conn:
            conv=uuid4()
            conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,account,conv,uuid4().hex))
        run,_=start_run(pool,owner,t,account,conv,uuid4())
        draft=mock_draft(pool,owner,t,account,run,MockProvider())
        with tenant_transaction(pool,t) as conn:
            digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        barrier=Barrier(2)
        def approve():
            barrier.wait(timeout=10)
            try:return ("approved",review(pool,owner,t,account,draft,digest,uuid4(),"approved")[0])
            except AgentDenied as exc:return ("denied",str(exc))
        def block():
            barrier.wait(timeout=10)
            try:return ("controlled",bool(set_control(pool,owner,t,account,conv,opt_out=True)))
            except Exception as exc:return ("error",repr(exc))
        with ThreadPoolExecutor(max_workers=2) as ex:
            a=ex.submit(approve)
            c=ex.submit(block)
            approval,control=a.result(timeout=30),c.result(timeout=30)
        assert approval[0] in ("approved","denied"),approval
        assert control==("controlled",True),control
        outcomes.append(approval[0])
        with psycopg.connect(db[0]) as conn:
            if approval[0]=="approved":
                status=conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,approval[1])).fetchone()
                assert status==("failed",),(approval,status)
                assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action='queue.process' AND target_id=%s",(t,approval[1])).fetchone()==(1,)
            else:
                assert approval[1]=="conversation blocked",approval
                assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND message_id IN (SELECT message_id FROM ai_review WHERE tenant_id=%s AND message_id IS NOT NULL AND draft_id=%s)",(t,t,draft)).fetchone()==(0,)


def test_privacy_tenant_deletion_ledger_and_isolation(db,delivery_case):
    """Tenant erasure removes every tenant-owned row, preserves the survivor and the ledger."""
    import json
    from backend import privacy
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    other_t=uuid4()
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'privacy survivor')",(other_t,))
        other_account,other_conv,other_mid=uuid4(),uuid4(),uuid4()
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram','privacy-other')",(other_t,other_account))
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'privacy-other')",(other_t,other_account,other_conv))
        conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound','privacy-other','survivor body')",(other_t,other_account,other_conv,other_mid))
        before=privacy.tenant_table_counts(conn,t)
        survivor=privacy.tenant_table_counts(conn,other_t)
        assert len(before)>=8
        assert {"tenant","channel_account","conversation","message","membership","audit_event","bitrix_installation","bitrix_line","bitrix_delivery"}<=set(before)
        assert privacy.tenant_table_counts(conn,t)==before,"preview must not change anything"
        preview=privacy.retention_preview(conn)
        assert preview["auto_delete"] is False
        assert set(preview["eligible"])=={"inbox_event","message","ai_draft","audit_event"}
        assert all(isinstance(v,int) for v in preview["eligible"].values())
        request_key=uuid4()
        with conn.transaction():
            result=privacy.delete_tenant(conn,t,request_key,"synthetic privacy deletion evidence")
        assert result["already_recorded"] is False
        assert result["counts"]==before and result["total_rows"]==sum(before.values())
        assert privacy.tenant_table_counts(conn,t)=={}
        assert privacy.tenant_table_counts(conn,other_t)==survivor
        row=conn.execute("SELECT id,tenant_id,reason,counts,total_rows FROM privacy_deletion_ledger WHERE request_key=%s",(request_key,)).fetchone()
        assert row[0]==result["ledger_id"] and row[1]==t and row[3]==before and row[4]==result["total_rows"]
        replay=privacy.delete_tenant(conn,t,request_key,"synthetic privacy deletion evidence")
        assert replay["already_recorded"] is True and replay["ledger_id"]==result["ledger_id"]
        with pytest.raises(privacy.PrivacyError,match="another tenant"):
            privacy.delete_tenant(conn,other_t,request_key,"conflict")
        assert privacy.tenant_table_counts(conn,other_t)==survivor
        for statement in ("UPDATE privacy_deletion_ledger SET reason='changed' WHERE request_key=%s",
                          "DELETE FROM privacy_deletion_ledger WHERE request_key=%s"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege,match="append-only"):
                with conn.transaction():
                    conn.execute(statement,(request_key,))
        exported=privacy.export_ledger(conn)
        assert [e["request_key"] for e in exported if e["request_key"]==str(request_key)]==[str(request_key)]
        json.dumps(exported)
    with psycopg.connect(db[1]) as rconn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            rconn.execute("SELECT count(*) FROM privacy_deletion_ledger")
        rconn.rollback()


def test_privacy_reapply_ledger_after_simulated_restore(db):
    """A restored pre-deletion database is erased again by replaying the external ledger."""
    from backend import privacy
    name="gateway_privacy_"+uuid4().hex
    with psycopg.connect(DSN,autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            dsn=make_conninfo(DSN,dbname=name)
            assert migrate(dsn,Path("migrations"))==29
            t,account,conv,mid=uuid4(),uuid4(),uuid4(),uuid4()
            with psycopg.connect(dsn,autocommit=True) as conn:
                conn.execute("INSERT INTO tenant VALUES (%s,'restored backup')",(t,))
                conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram','restored')",(t,account))
                conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'restored')",(t,account,conv))
                conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound','restored','restored body')",(t,account,conv,mid))
                before=privacy.tenant_table_counts(conn,t)
                assert set(before)=={"tenant","channel_account","conversation","message"}
                ledger_id,request_key=uuid4(),uuid4()
                entries=[{"id":str(ledger_id),"tenant_id":str(t),"request_key":str(request_key),"reason":"reapply after restore","counts":{},"total_rows":0}]
                with conn.transaction():
                    results=privacy.reapply_ledger(conn,entries)
                assert results[0]["already_recorded"] is False and results[0]["ledger_id"]==ledger_id
                assert results[0]["counts"]==before
                assert privacy.tenant_table_counts(conn,t)=={}
                exported=privacy.export_ledger(conn)
                assert exported[0]["id"]==str(ledger_id) and exported[0]["tenant_id"]==str(t)
                with conn.transaction():
                    again=privacy.reapply_ledger(conn,entries)
                assert again[0]["already_recorded"] is True
                assert len(privacy.export_ledger(conn))==1
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_privacy_canary_end_to_end_redaction(db,delivery_case,webhook_case,caplog):
    """Synthetic PII/secret markers must not leak through errors, logs, audit or mock HTTP."""
    import json
    import logging
    import httpx
    from fastapi.testclient import TestClient
    from backend.main import create_app
    from backend.credentials import Keyring,store,load,CredentialError
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    from backend.connectors.telegram_ingress import process_pending_telegram
    from backend.connectors.max import MaxClient
    from backend.connectors.max_worker import work_max_once
    from backend.auth import send_message
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from backend.ai_boundary import read_tool,SAFE_DRAFT
    from backend.ai_review import review,AgentDenied
    from backend.provision_browser import provision
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    pool_w,tw,aw,userw,iw,secretw,payloadw,appw=webhook_case
    pii="PII-CANARY-"+uuid4().hex
    secret="SECRET-CANARY-"+uuid4().hex
    bodies=[]
    caplog.set_level(logging.DEBUG)
    # 1. Telegram webhook: wrong secret is rejected without echoing either marker.
    with TestClient(appw) as web:
        bad=json.loads(json.dumps(payloadw))
        bad["message"]["text"]=pii
        response=web.post(f"/v1/webhooks/telegram/{iw}",json=bad,headers={"X-Telegram-Bot-Api-Secret-Token":secret})
        bodies.append(response.text)
        assert response.status_code==403 and pii not in response.text and secret not in response.text
        response=web.post(f"/v1/webhooks/telegram/{iw}",json=bad,headers={"X-Telegram-Bot-Api-Secret-Token":secretw})
        bodies.append(response.text)
        assert response.status_code==200
    assert process_pending_telegram(pool_w,userw,tw)
    # 2. AI tools expose metadata only, never raw message text.
    ai_user=uuid4()
    with psycopg.connect(db[0]) as conn:
        tw_conv=conn.execute("SELECT id FROM conversation WHERE tenant_id=%s",(tw,)).fetchone()[0]
        conn.execute("INSERT INTO app_user VALUES (%s,true)",(ai_user,))
        conn.execute("INSERT INTO membership VALUES (%s,%s,'owner',true)",(tw,ai_user))
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(tw,))
    run,_=start_run(pool_w,ai_user,tw,aw,tw_conv,uuid4())
    assert pii not in json.dumps(read_tool(pool_w,ai_user,tw,aw,run,"current_conversation",{}))
    draft=mock_draft(pool_w,ai_user,tw,aw,run,MockProvider())
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT body FROM ai_draft WHERE tenant_id=%s AND id=%s",(tw,draft)).fetchone()==(SAFE_DRAFT,)
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(tw,draft)).fetchone()[0]
    with pytest.raises(AgentDenied) as denied:
        review(pool_w,ai_user,tw,aw,draft,digest,uuid4(),"bogus "+pii)
    assert pii not in str(denied.value)
    # 3. Credential failures never echo plaintext; ciphertext has no marker.
    token=("123:"+secret).encode()
    store(pool,owner,t,account,"telegram",ring,token)
    wrong=Keyring({ring.current:secrets.token_bytes(32)},ring.current)
    with pytest.raises(CredentialError) as badkey:
        load(pool,service,t,account,"telegram",wrong)
    assert secret not in str(badkey.value)
    with psycopg.connect(db[0]) as conn:
        nonce,ciphertext=conn.execute("SELECT nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s AND account_id=%s AND provider='telegram'",(t,account)).fetchone()
        assert secret.encode() not in bytes(nonce)+bytes(ciphertext)
    # 4. Telegram and MAX mock HTTP errors echoing markers are never stored or logged.
    with psycopg.connect(db[0]) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
    tg_mid=send_message(pool,owner,t,account,conv,"body "+pii,uuid4())
    def telegram_error(request):
        return httpx.Response(500,json={"ok":False,"description":secret+" "+pii})
    assert work_telegram_once(pool,service,t,ring,TelegramClient(httpx.MockTransport(telegram_error)))
    max_account,max_conv,max_mid=uuid4(),uuid4(),uuid4()
    with psycopg.connect(db[0]) as conn:
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'max','canary-max')",(t,max_account))
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,'777')",(t,max_account,max_conv))
    store(pool,owner,t,max_account,"max",ring,secret.encode())
    max_mid=send_message(pool,owner,t,max_account,max_conv,"body "+pii,uuid4())
    def max_error(request):
        assert request.url.host=="platform-api2.max.ru"
        return httpx.Response(401,json={"error":secret,"detail":pii})
    assert work_max_once(pool,service,t,ring,MaxClient(httpx.MockTransport(max_error)))
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,tg_mid)).fetchone()[0] in ("pending","uncertain")
        assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,max_mid)).fetchone()==("failed",)
        for (error,) in conn.execute("SELECT last_error FROM outbox WHERE tenant_id=%s",(t,)).fetchall():
            if error: assert pii not in error and secret not in error
    # 5. Browser login errors are generic; responses/logs do not echo submitted values.
    name="canary-"+owner.hex
    with psycopg.connect(db[0]) as conn:
        provision(conn,owner,name,"long-test-password")
    with browser_login_pool(db) as browser:
        app=create_app(browser_config=(browser,pool,"https://testserver",secrets.token_bytes(32)))
        with TestClient(app,base_url="https://testserver") as client:
            assert client.get("/login").status_code==200
            csrf=client.cookies.get("__Host-gateway_csrf")
            for login,password in ((pii,secret),(name,secret)):
                response=client.post("/session/login",data={"login":login,"password":password,"csrf":csrf},
                                     headers={"Origin":"https://testserver"},follow_redirects=False)
                bodies.append(response.text)
                assert response.status_code==403 and pii not in response.text and secret not in response.text
    # 6. Audit log rows and captured logs contain none of the canary values.
    with psycopg.connect(db[0]) as conn:
        for (row,) in conn.execute("SELECT row_to_json(a)::text FROM audit_event a WHERE tenant_id IN (%s,%s)",(t,tw)).fetchall():
            assert pii not in row and secret not in row
        for (row,) in conn.execute("SELECT row_to_json(a)::text FROM ai_control_audit a WHERE tenant_id IN (%s,%s)",(t,tw)).fetchall():
            assert pii not in row and secret not in row
    assert pii not in caplog.text and secret not in caplog.text
    for body in bodies:
        assert pii not in body and secret not in body


def test_ai_admin_control_audit_and_pending_cancellation(db,delivery_case):
    """Policy edit is audited by DB trigger; disabling cancels only pending AI replies."""
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from backend.ai_review import review
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0],autocommit=True) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        inserted=conn.execute("SELECT id,db_login,control_name,tenant_id,account_id,old_enabled,new_enabled,operation FROM ai_control_audit WHERE tenant_id=%s ORDER BY id DESC LIMIT 1",(t,)).fetchone()
        assert inserted[1:]==("postgres","ai_policy",t,None,None,True,"INSERT"),inserted
        before_count=conn.execute("SELECT count(*) FROM ai_control_audit").fetchone()[0]
        conn.execute("UPDATE ai_policy SET enabled=true WHERE tenant_id=%s",(t,))
        assert conn.execute("SELECT count(*) FROM ai_control_audit").fetchone()[0]==before_count
        conv2=uuid4()
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,account,conv2,uuid4().hex))
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    reply,_=review(pool,owner,t,account,draft,digest,uuid4(),"approved")
    run2,_=start_run(pool,owner,t,account,conv2,uuid4())
    draft2=mock_draft(pool,owner,t,account,run2,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest2=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft2)).fetchone()[0]
    reply2,_=review(pool,owner,t,account,draft2,digest2,uuid4(),"approved")
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("UPDATE outbox SET status='processing',lease_token=%s,lease_expires_at=now()+interval '5 minutes' WHERE tenant_id=%s AND message_id=%s",(uuid4(),t,reply2))
        conn.execute("UPDATE ai_policy SET enabled=false WHERE tenant_id=%s",(t,))
        audit=conn.execute("SELECT id,old_enabled,new_enabled,operation FROM ai_control_audit WHERE tenant_id=%s ORDER BY id DESC LIMIT 1",(t,)).fetchone()
        assert audit[1:]==(True,False,"UPDATE"),audit
        assert conn.execute("SELECT status,last_error FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==("failed","ai administrative control disabled")
        assert conn.execute("SELECT status,lease_token IS NOT NULL FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply2)).fetchone()==("processing",True)
        assert conn.execute("SELECT audit_id,tenant_id,message_id FROM ai_control_cancellation WHERE tenant_id=%s",(t,)).fetchall()==[(audit[0],t,reply)]
        conn.execute("UPDATE ai_policy SET enabled=true WHERE tenant_id=%s",(t,))
        assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==("failed",)
        assert conn.execute("SELECT count(*) FROM ai_control_cancellation WHERE tenant_id=%s",(t,)).fetchone()==(1,)
    for table in ("ai_control_audit","ai_control_cancellation"):
        with psycopg.connect(db[1]) as rconn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                rconn.execute("SELECT count(*) FROM "+table)
            rconn.rollback()
    with psycopg.connect(db[0],autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege,match="append-only"):
            conn.execute("UPDATE ai_control_audit SET new_enabled=false WHERE id=%s",(audit[0],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege,match="append-only"):
            conn.execute("DELETE FROM ai_control_cancellation WHERE tenant_id=%s",(t,))


def test_ai_admin_account_and_global_kill_switch_cancel_scoped_pending(db,delivery_case):
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from backend.ai_review import review
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        second_account=uuid4()
        conn.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram',%s)",(t,second_account,uuid4().hex))
    def pending_reply(acct):
        with psycopg.connect(db[0],autocommit=True) as conn:
            conv=uuid4()
            conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,acct,conv,uuid4().hex))
        run,_=start_run(pool,owner,t,acct,conv,uuid4())
        draft=mock_draft(pool,owner,t,acct,run,MockProvider())
        with tenant_transaction(pool,t) as conn:
            digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        return review(pool,owner,t,acct,draft,digest,uuid4(),"approved")[0]
    reply_a=pending_reply(account)
    reply_b=pending_reply(second_account)
    try:
        with psycopg.connect(db[0],autocommit=True) as conn:
            conn.execute("INSERT INTO ai_account_control(tenant_id,account_id,enabled) VALUES (%s,%s,false)",(t,account))
            row=conn.execute("SELECT id,control_name,tenant_id,account_id,old_enabled,new_enabled,operation FROM ai_control_audit WHERE tenant_id=%s ORDER BY id DESC LIMIT 1",(t,)).fetchone()
            assert row[1:]==("ai_account_control",t,account,None,False,"INSERT"),row
            assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply_a)).fetchone()==("failed",)
            assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply_b)).fetchone()==("pending",)
            assert conn.execute("SELECT message_id FROM ai_control_cancellation WHERE tenant_id=%s ORDER BY message_id",(t,)).fetchall()==[(reply_a,)]
            conn.execute("UPDATE ai_global_control SET enabled=false WHERE singleton")
            grow=conn.execute("SELECT id,control_name,tenant_id,account_id,old_enabled,new_enabled,operation FROM ai_control_audit ORDER BY id DESC LIMIT 1").fetchone()
            assert grow[1:]==("ai_global_control",None,None,True,False,"UPDATE"),grow
            assert conn.execute("SELECT status FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply_b)).fetchone()==("failed",)
            assert conn.execute("SELECT count(*) FROM ai_control_cancellation WHERE tenant_id=%s AND audit_id=%s AND message_id=%s",(t,grow[0],reply_b)).fetchone()==(1,)
            assert conn.execute("SELECT count(*) FROM ai_control_cancellation WHERE tenant_id=%s AND audit_id=%s",(t,grow[0])).fetchone()==(1,)
            assert conn.execute("SELECT count(*) FROM ai_control_cancellation WHERE tenant_id=%s",(t,)).fetchone()==(2,)
    finally:
        with psycopg.connect(db[0],autocommit=True) as conn:
            conn.execute("UPDATE ai_global_control SET enabled=true WHERE singleton")
            conn.execute("DELETE FROM ai_account_control WHERE tenant_id=%s AND account_id=%s",(t,account))


def test_ai_denied_operations_leave_durable_audit(db,delivery_case,monkeypatch,caplog):
    """AgentDenied is audited after rollback, does not change domain state and is not masked."""
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_boundary import read_tool
    from backend.ai_review import review,set_control,edit_draft
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0],autocommit=True) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        before_outbox=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]
    def denied(action,target):
        with psycopg.connect(db[0]) as conn:
            return conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action=%s AND target_id=%s AND result='denied'",(t,action,target)).fetchone()[0]
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with pytest.raises(AgentDenied):mock_draft(pool,owner,t,account,run,MockProvider())
    assert denied("ai.draft",run)==1
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    with pytest.raises(AgentDenied,match="invalid decision"):
        review(pool,owner,t,account,draft,digest,uuid4(),"bogus")
    assert denied("ai.review",draft)==1
    # opt-out blocks start_run, read_tool and review; each denial is recorded after rollback.
    assert set_control(pool,owner,t,account,conv,opt_out=True)
    with pytest.raises(AgentDenied,match="conversation blocked"):
        start_run(pool,owner,t,account,conv,uuid4())
    assert denied("ai.start",conv)==1
    assert set_control(pool,owner,t,account,conv,opt_out=False)
    run2,_=start_run(pool,owner,t,account,conv,uuid4())
    assert set_control(pool,owner,t,account,conv,opt_out=True)
    with pytest.raises(AgentDenied,match="conversation blocked"):
        read_tool(pool,owner,t,account,run2,"current_conversation",{})
    assert denied("ai.tool",run2)==1
    with pytest.raises(AgentDenied,match="conversation blocked"):
        review(pool,owner,t,account,draft,digest,uuid4(),"approved")
    assert denied("ai.review",draft)==2
    assert set_control(pool,owner,t,account,conv,opt_out=False)
    with pytest.raises(AgentDenied,match="invalid draft"):
        edit_draft(pool,owner,t,account,draft,"bad\x00")
    assert denied("ai.edit",draft)==1
    ghost=uuid4()
    with pytest.raises(AgentDenied,match="conversation unavailable"):
        set_control(pool,owner,t,account,ghost,opt_out=True)
    assert denied("ai.control",ghost)==1
    # kill switch denial
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("INSERT INTO ai_account_control(tenant_id,account_id,enabled) VALUES (%s,%s,false)",(t,account))
    try:
        with pytest.raises(AgentDenied,match="agent disabled"):
            review(pool,owner,t,account,draft,digest,uuid4(),"approved")
        assert denied("ai.review",draft)==3
    finally:
        with psycopg.connect(db[0],autocommit=True) as conn:
            conn.execute("DELETE FROM ai_account_control WHERE tenant_id=%s AND account_id=%s",(t,account))
    # stale conversation context denial
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound',%s,'newer context')",(t,account,conv,uuid4(),str(uuid4())))
    with pytest.raises(AgentDenied,match="stale conversation context"):
        review(pool,owner,t,account,draft,digest,uuid4(),"approved")
    assert denied("ai.review",draft)==4
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]==before_outbox
        assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,draft)).fetchone()==(0,)
    # audit persistence failure must not mask the original AgentDenied
    import backend.audit as audit_module
    def boom(*args,**kwargs):raise RuntimeError("audit unavailable")
    monkeypatch.setattr(audit_module,"_append",boom)
    before=denied("ai.review",draft)
    with pytest.raises(AgentDenied,match="invalid decision"):
        review(pool,owner,t,account,draft,digest,uuid4(),"bogus-again")
    assert before==denied("ai.review",draft)==4


def test_ai_review_http_denies_stale_context_and_revoked_account(db,delivery_case):
    """HTTP approve is rejected for stale context and after account revoke, with no outbox."""
    from backend.provision_browser import provision
    from backend.main import create_app
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from fastapi.testclient import TestClient
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    name="ai-http-deny-"+owner.hex
    with psycopg.connect(db[0],autocommit=True) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
        provision(conn,owner,name,"long-test-password")
    run,_=start_run(pool,owner,t,account,conv,uuid4())
    draft=mock_draft(pool,owner,t,account,run,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("INSERT INTO message(tenant_id,account_id,conversation_id,id,direction,idempotency_key,body) VALUES (%s,%s,%s,%s,'inbound',%s,'new context')",(t,account,conv,uuid4(),str(uuid4())))
        before=conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]
        conv2=uuid4()
        conn.execute("INSERT INTO conversation(tenant_id,account_id,id,external_chat_id) VALUES (%s,%s,%s,%s)",(t,account,conv2,uuid4().hex))
    run2,_=start_run(pool,owner,t,account,conv2,uuid4())
    draft2=mock_draft(pool,owner,t,account,run2,MockProvider())
    with tenant_transaction(pool,t) as conn:
        digest2=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft2)).fetchone()[0]
    with browser_login_pool(db) as browser:
        app=create_app(browser_config=(browser,pool,"https://testserver",secrets.token_bytes(32)))
        with TestClient(app,base_url="https://testserver") as client:
            assert client.get("/login").status_code==200
            assert client.post("/session/login",data={"login":name,"password":"long-test-password","csrf":client.cookies.get("__Host-gateway_csrf")},headers={"Origin":"https://testserver"},follow_redirects=False).status_code==303
            csrf=client.cookies.get("__Host-gateway_csrf")
            headers={"Origin":"https://testserver","X-CSRF-Token":csrf}
            base="/api/v1/ui/ai/"+str(account)+"/"
            response=client.post(base+str(draft)+"/approve",json={"body_hash":digest,"request_key":str(uuid4())},headers=headers)
            assert response.status_code==409
            response=client.post("/api/v1/ui/accounts/"+str(account)+"/revoke",json={"request_key":str(uuid4()),"confirmation":"revoke"},headers=headers)
            assert response.status_code==200
            response=client.post(base+str(draft2)+"/approve",json={"body_hash":digest2,"request_key":str(uuid4())},headers=headers)
            assert response.status_code in (403,409)
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()[0]==before
        assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s",(t,)).fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM audit_event WHERE tenant_id=%s AND action='ai.review' AND result='denied'",(t,)).fetchone()[0]>=2
        assert conn.execute("SELECT active FROM channel_account WHERE tenant_id=%s AND id=%s",(t,account)).fetchone()==(False,)


def test_ai_concurrent_approve_vs_admin_policy_disable(db,delivery_case):
    """Approval racing an administrative policy disable must never leave a pending reply."""
    from backend.ai_agent import start_run,mock_draft,MockProvider,AgentDenied
    from backend.ai_review import review
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0],autocommit=True) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    outcomes=[]
    for n in range(6):
        run,_=start_run(pool,owner,t,account,conv,uuid4())
        draft=mock_draft(pool,owner,t,account,run,MockProvider())
        with tenant_transaction(pool,t) as conn:
            digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        barrier=Barrier(2)
        def approve():
            barrier.wait(timeout=10)
            try:return ("approved",review(pool,owner,t,account,draft,digest,uuid4(),"approved")[0])
            except AgentDenied as exc:return ("denied",str(exc))
            except Exception as exc:return ("error",repr(exc))
        def disable():
            barrier.wait(timeout=10)
            try:
                with psycopg.connect(db[0],autocommit=True) as conn:
                    conn.execute("UPDATE ai_policy SET enabled=false WHERE tenant_id=%s",(t,))
                return ("disabled",True)
            except Exception as exc:return ("error",repr(exc))
        try:
            with ThreadPoolExecutor(max_workers=2) as ex:
                a=ex.submit(approve)
                d=ex.submit(disable)
                approval,disabled=a.result(timeout=30),d.result(timeout=30)
            assert approval[0] in ("approved","denied"),approval
            assert disabled==("disabled",True),disabled
            outcomes.append(approval[0])
            with psycopg.connect(db[0]) as conn:
                if approval[0]=="approved":
                    row=conn.execute("SELECT status,last_error FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,approval[1])).fetchone()
                    assert row==("failed","ai administrative control disabled"),(approval,row)
                    assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,draft)).fetchone()==(1,)
                else:
                    assert approval[1]=="agent disabled",approval
                    assert conn.execute("SELECT count(*) FROM ai_review WHERE tenant_id=%s AND draft_id=%s",(t,draft)).fetchone()==(0,)
                    assert conn.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s AND message_id IN (SELECT message_id FROM ai_review WHERE tenant_id=%s AND draft_id=%s AND message_id IS NOT NULL)",(t,t,draft)).fetchone()==(0,)
        finally:
            with psycopg.connect(db[0],autocommit=True) as conn:
                conn.execute("UPDATE ai_policy SET enabled=true WHERE tenant_id=%s",(t,))
    assert set(outcomes)<={"approved","denied"}


def test_ai_worker_claim_vs_admin_policy_disable(db,delivery_case):
    """Disable before claim prevents HTTP; a claimed in-flight send completes and is not cancelled."""
    import time
    import httpx
    from backend.ai_agent import start_run,mock_draft,MockProvider
    from backend.ai_review import review
    from backend.credentials import store
    from backend.connectors.telegram import TelegramClient,work_telegram_once
    case,mid=delivery_case
    pool,t,foreign,owner,service,ring,auth,make,i,account,binding=case
    with psycopg.connect(db[0],autocommit=True) as conn:
        conv=conn.execute("SELECT conversation_id FROM message WHERE tenant_id=%s AND id=%s",(t,mid)).fetchone()[0]
        conn.execute("INSERT INTO ai_policy VALUES (%s,true)",(t,))
    store(pool,owner,t,account,"telegram",ring,("123:"+secrets.token_hex(16)).encode())
    def make_reply():
        run,_=start_run(pool,owner,t,account,conv,uuid4())
        draft=mock_draft(pool,owner,t,account,run,MockProvider())
        with tenant_transaction(pool,t) as conn:
            digest=conn.execute("SELECT body_hash FROM ai_draft WHERE tenant_id=%s AND id=%s",(t,draft)).fetchone()[0]
        return review(pool,owner,t,account,draft,digest,uuid4(),"approved")[0]
    # Disable first: the pending AI reply is cancelled and the worker makes no HTTP call.
    reply=make_reply()
    calls=[]
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("UPDATE ai_policy SET enabled=false WHERE tenant_id=%s",(t,))
    def forbidden(request):
        calls.append(request)
        return httpx.Response(200,json={"ok":True,"result":{"message_id":1}})
    assert work_telegram_once(pool,service,t,ring,TelegramClient(httpx.MockTransport(forbidden))) is False
    assert calls==[]
    with psycopg.connect(db[0]) as conn:
        assert conn.execute("SELECT status,last_error FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()==("failed","ai administrative control disabled")
    with psycopg.connect(db[0],autocommit=True) as conn:
        conn.execute("UPDATE ai_policy SET enabled=true WHERE tenant_id=%s",(t,))
    outcomes=[]
    for n in range(6):
        reply=make_reply()
        barrier=Barrier(2)
        called=[]
        def handler(request):
            called.append(request)
            time.sleep(0.12)
            return httpx.Response(200,json={"ok":True,"result":{"message_id":7000+n}})
        def worker():
            barrier.wait(timeout=10)
            try:return ("worker",work_telegram_once(pool,service,t,ring,TelegramClient(httpx.MockTransport(handler))))
            except Exception as exc:return ("error",repr(exc))
        def disable():
            barrier.wait(timeout=10)
            try:
                with psycopg.connect(db[0],autocommit=True) as conn:
                    conn.execute("UPDATE ai_policy SET enabled=false WHERE tenant_id=%s",(t,))
                return ("disabled",True)
            except Exception as exc:return ("error",repr(exc))
        try:
            with ThreadPoolExecutor(max_workers=2) as ex:
                w=ex.submit(worker)
                d=ex.submit(disable)
                w,d=w.result(timeout=30),d.result(timeout=30)
            assert w[0]!="error" and d==("disabled",True),(w,d)
            with psycopg.connect(db[0]) as conn:
                row=conn.execute("SELECT status,last_error FROM outbox WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()
                cancels=conn.execute("SELECT count(*) FROM ai_control_cancellation WHERE tenant_id=%s AND message_id=%s",(t,reply)).fetchone()[0]
            if called:
                assert row[0]=="accepted",(w,row)
                assert cancels==0
                outcomes.append("sent")
            else:
                assert row==("failed","ai administrative control disabled"),row
                assert cancels==1,(row,cancels)
                outcomes.append("cancelled")
        finally:
            with psycopg.connect(db[0],autocommit=True) as conn:
                conn.execute("UPDATE ai_policy SET enabled=true WHERE tenant_id=%s",(t,))
    assert len(outcomes)==6
