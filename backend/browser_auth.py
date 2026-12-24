import hashlib
import hmac
import secrets
from uuid import uuid4
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

HASHER=PasswordHasher(time_cost=2,memory_cost=19456,parallelism=1)
DUMMY=HASHER.hash(secrets.token_urlsafe(32))

class AuthError(Exception):
    pass

def digest(value):
    return hashlib.sha256(value.encode()).digest()

def normalize(login):
    return login.strip().lower()

def _audit(conn,user,action,result):
    conn.execute("INSERT INTO auth_audit(id,user_id,action,result,request_id) VALUES (%s,%s,%s,%s,%s)",(uuid4(),user,action,result,uuid4()))

def _new(conn,user=None,tenant=None,created=None):
    token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
    conn.execute("""INSERT INTO browser_session(verifier,user_id,tenant_id,csrf_hash,created_at)
      VALUES (%s,%s,%s,%s,COALESCE(%s,clock_timestamp()))""",(digest(token),user,tenant,digest(csrf),created))
    return token,csrf

def anonymous(pool):
    with pool.connection() as conn,conn.transaction():
        conn.execute("SELECT cleanup_anonymous_sessions()")
        return _new(conn)

def _session(conn,token,csrf=None,lock=False):
    if not isinstance(token,str) or len(token)!=43:raise AuthError("Сессия истекла")
    row=conn.execute("""SELECT user_id,tenant_id,csrf_hash,created_at FROM browser_session
      WHERE verifier=%s AND revoked_at IS NULL AND created_at>clock_timestamp()-interval '8 hours'
      AND last_seen_at>clock_timestamp()-interval '30 minutes'"""+(" FOR UPDATE" if lock else ""),(digest(token),)).fetchone()
    if not row:raise AuthError("Сессия истекла")
    if csrf is not None and (not isinstance(csrf,str) or not hmac.compare_digest(bytes(row[2]),digest(csrf))):raise AuthError("Недействительный запрос")
    return row

def _members(conn,user):
    return conn.execute("SELECT * FROM browser_memberships(%s)",(user,)).fetchall()

def principal(pool,token,csrf=None):
    with pool.connection() as conn,conn.transaction():
        row=_session(conn,token,csrf,lock=True)
        if row[0] is None:raise AuthError("Требуется вход")
        members=dict(_members(conn,row[0]))
        if not members or (row[1] is not None and row[1] not in members):raise AuthError("Доступ запрещён")
        conn.execute("UPDATE browser_session SET last_seen_at=clock_timestamp() WHERE verifier=%s",(digest(token),))
        return row[0],row[1],members

def login(pool,token,csrf,login_name,password,ip,pepper):
    if not isinstance(csrf,str) or not csrf:raise AuthError("Недействительный запрос")
    name=normalize(login_name)
    if not 1<=len(name)<=128 or not 1<=len(password)<=128:raise AuthError("Неверный логин или пароль")
    buckets=sorted((hmac.digest(pepper,("login:"+name).encode(),"sha256"),hmac.digest(pepper,("ip:"+ip).encode(),"sha256")))
    limits={hmac.digest(pepper,("login:"+name).encode(),"sha256"):5,hmac.digest(pepper,("ip:"+ip).encode(),"sha256"):30}
    result=None
    error="Неверный логин или пароль"
    with pool.connection() as conn,conn.transaction():
        old=_session(conn,token,csrf,True)
        if old[0] is not None:raise AuthError("Сначала выйдите из системы")
        blocked=False
        for bucket in buckets:
            conn.execute("INSERT INTO login_throttle VALUES (%s,clock_timestamp(),0) ON CONFLICT DO NOTHING",(bucket,))
            count=conn.execute("""UPDATE login_throttle SET failures=CASE WHEN window_start<=clock_timestamp()-interval '15 minutes' THEN 0 ELSE failures END,
              window_start=CASE WHEN window_start<=clock_timestamp()-interval '15 minutes' THEN clock_timestamp() ELSE window_start END
              WHERE bucket=%s RETURNING failures""",(bucket,)).fetchone()[0]
            blocked=blocked or count>=limits[bucket]
        if blocked:
            error="Слишком много попыток. Повторите через 15 минут"
            _audit(conn,None,"login","denied")
        else:
            # Transaction-scoped cluster-wide slots bound simultaneous Argon2 work.
            if not any(conn.execute("SELECT pg_try_advisory_xact_lock(718202604,%s)",(slot,)).fetchone()[0] for slot in range(4)):
                raise AuthError("Слишком много попыток. Повторите позже")
            conn.execute("SELECT pg_advisory_xact_lock(718202605,hashtext(%s))",(name,))
            credential=conn.execute("SELECT user_id,password_hash FROM login_credential WHERE login=%s",(name,)).fetchone()
            try:valid=HASHER.verify(credential[1] if credential else DUMMY,password)
            except VerificationError:valid=False
            members=_members(conn,credential[0]) if valid and credential else []
            if members:
                conn.execute("UPDATE browser_session SET revoked_at=clock_timestamp() WHERE verifier=%s",(digest(token),))
                result=_new(conn,credential[0],members[0][0] if len(members)==1 else None)
                _audit(conn,credential[0],"login","success")
            else:
                for bucket in buckets:conn.execute("UPDATE login_throttle SET failures=failures+1 WHERE bucket=%s",(bucket,))
                _audit(conn,None,"login","denied")
    if result is None:raise AuthError(error)
    return result

def switch(pool,token,csrf,tenant):
    if not isinstance(csrf,str) or not csrf:raise AuthError("Недействительный запрос")
    with pool.connection() as conn,conn.transaction():
        row=_session(conn,token,csrf,True)
        if not row[0] or tenant not in dict(_members(conn,row[0])):raise AuthError("Доступ запрещён")
        conn.execute("UPDATE browser_session SET revoked_at=clock_timestamp() WHERE verifier=%s",(digest(token),))
        result=_new(conn,row[0],tenant,row[3])
        _audit(conn,row[0],"tenant.switch","success")
        return result

def logout(pool,token,csrf):
    if not isinstance(csrf,str) or not csrf:raise AuthError("Недействительный запрос")
    with pool.connection() as conn,conn.transaction():
        row=_session(conn,token,csrf,True)
        conn.execute("UPDATE browser_session SET revoked_at=clock_timestamp() WHERE verifier=%s",(digest(token),))
        _audit(conn,row[0],"logout","success")
