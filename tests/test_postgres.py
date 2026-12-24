import os
from pathlib import Path
from uuid import uuid4
import pytest
import psycopg
from psycopg_pool import ConnectionPool
from backend.migrate import migrate
from backend.tenant import tenant_transaction

DSN = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="real PostgreSQL DSN required")

@pytest.fixture(scope="module")
def seeded():
    assert migrate(DSN, Path("migrations")) == 1
    assert migrate(DSN, Path("migrations")) == 0
    a,b,account = uuid4(),uuid4(),uuid4()
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO tenant VALUES (%s,'A'),(%s,'B')",(a,b))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','same')",(b,account))
        conn.execute("CREATE ROLE gateway_test_login LOGIN IN ROLE gateway_runtime")
    return a,b,account

def test_migration_repeat(seeded):
    assert migrate(DSN, Path("migrations")) == 0

def test_rollback_and_checksum(seeded,tmp_path):
    p=tmp_path/"002_failure.sql"
    p.write_text("CREATE TABLE rollback_probe(id int); SELECT 1/0;")
    with pytest.raises(psycopg.Error):
        migrate(DSN,tmp_path)
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT to_regclass('rollback_probe')").fetchone()[0] is None
        assert conn.execute("SELECT count(*) FROM schema_history WHERE version='002_failure.sql'").fetchone()[0]==0
    p.unlink()
    (tmp_path/"001_core.sql").write_text("SELECT 1;")
    with pytest.raises(RuntimeError,match="checksum"):
        migrate(DSN,tmp_path)

def test_runtime_role(seeded):
    with psycopg.connect(DSN) as conn:
        assert conn.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname='gateway_runtime'").fetchone()==(False,False)
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE tableowner='gateway_runtime'").fetchone()[0]==0

def test_cross_tenant_crud(seeded):
    a,b,account=seeded
    with psycopg.connect(DSN) as conn:
        conn.execute("SET LOCAL ROLE gateway_runtime")
        conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(a),))
        assert conn.execute("SELECT id FROM tenant").fetchall()==[(a,)]
        assert conn.execute("SELECT * FROM channel_account").fetchall()==[]
        assert conn.execute("UPDATE channel_account SET external_id='x' WHERE tenant_id=%s",(b,)).rowcount==0
        assert conn.execute("DELETE FROM channel_account WHERE tenant_id=%s",(b,)).rowcount==0
        with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
            conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','x')",(b,uuid4()))
        conn.execute("INSERT INTO channel_account VALUES (%s,%s,'telegram','same')",(a,uuid4()))
        with pytest.raises(psycopg.errors.ForeignKeyViolation),conn.transaction():
            conn.execute("INSERT INTO conversation VALUES (%s,%s,%s,'chat')",(a,account,uuid4()))

def test_no_context_and_pool_reuse(seeded):
    a,b,_=seeded
    # Test-only role switch on privileged connection; runtime SQL executes as gateway_runtime.
    with ConnectionPool(DSN,min_size=1,max_size=1) as pool:
        with tenant_transaction(pool,a) as conn:
            conn.execute("SET LOCAL ROLE gateway_runtime")
            assert conn.execute("SELECT id FROM tenant").fetchall()==[(a,)]
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE gateway_runtime")
                assert conn.execute("SELECT id FROM tenant").fetchall()==[]
                with pytest.raises(psycopg.errors.InsufficientPrivilege),conn.transaction():
                    conn.execute("INSERT INTO tenant VALUES (%s,'denied')",(uuid4(),))
        with tenant_transaction(pool,b) as conn:
            conn.execute("SET LOCAL ROLE gateway_runtime")
            assert conn.execute("SELECT id FROM tenant").fetchall()==[(b,)]
