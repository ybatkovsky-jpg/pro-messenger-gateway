"""Run only with trusted provisioning DSN; never exposed over HTTP."""
import argparse
import getpass
import os
from uuid import UUID
import psycopg
from backend.browser_auth import HASHER,normalize,_audit

def provision(conn,user,login,password):
    login=normalize(login)
    if not 1<=len(login)<=128 or not 12<=len(password)<=128:
        raise ValueError("Недопустимый логин или пароль")
    with conn.transaction():
        if not conn.execute("""SELECT 1 FROM app_user u JOIN membership m ON m.user_id=u.id
          WHERE u.id=%s AND u.active AND m.active AND m.role IN ('owner','admin','operator','auditor')""",(user,)).fetchone():
            raise ValueError("Нет активной пользовательской роли")
        conn.execute("""INSERT INTO login_credential(user_id,login,password_hash) VALUES (%s,%s,%s)
          ON CONFLICT(user_id) DO UPDATE SET login=EXCLUDED.login,password_hash=EXCLUDED.password_hash,changed_at=clock_timestamp()""",(user,login,HASHER.hash(password)))
        conn.execute("UPDATE browser_session SET revoked_at=clock_timestamp() WHERE user_id=%s AND revoked_at IS NULL",(user,))
        _audit(conn,user,"provision","success")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("user",type=UUID)
    parser.add_argument("login")
    args=parser.parse_args()
    password=getpass.getpass("Пароль: ")
    if password!=getpass.getpass("Повторите пароль: "):raise SystemExit("Пароли не совпадают")
    with psycopg.connect(os.environ["GATEWAY_PROVISION_DSN"]) as conn:
        provision(conn,args.user,args.login,password)

if __name__=="__main__":main()
