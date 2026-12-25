"""Run only on disposable migrated PG16. No provider traffic."""
import argparse, asyncio, hashlib, json, math, os, secrets, time
from uuid import uuid4
import httpx
import psycopg
from psycopg_pool import ConnectionPool
import uvicorn
from backend.main import create_app
from backend.connectors.telegram_ingress import process_pending_telegram

async def run(count=9000, interval=.1):
    if os.environ.get("GATEWAY_DISPOSABLE")!="YES":raise RuntimeError("disposable database required")
    admin=os.environ["LOAD_ADMIN_DSN"]
    runtime=os.environ["LOAD_RUNTIME_DSN"]
    t,a,u,i=[uuid4() for _ in range(4)]
    secret=secrets.token_urlsafe(32)
    with psycopg.connect(admin) as c:
        assert c.execute("SHOW server_version_num").fetchone()[0].startswith("16")
        c.execute("INSERT INTO tenant VALUES (%s,'synthetic load')",(t,))
        c.execute("INSERT INTO app_user VALUES (%s,true)",(u,))
        c.execute("INSERT INTO membership VALUES (%s,%s,'service',true)",(t,u))
        c.execute("INSERT INTO channel_account(tenant_id,id,provider,external_id) VALUES (%s,%s,'telegram',%s)",(t,a,str(a)))
        c.execute("INSERT INTO telegram_installation(opaque_id,tenant_id,account_id,service_user_id,secret_hash,bot_id) VALUES (%s,%s,%s,%s,%s,999)",(i,t,a,u,hashlib.sha256(secret.encode()).digest()))
    with ConnectionPool(runtime,min_size=2,max_size=16) as pool:
        import socket
        sock=socket.socket()
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(create_app(pool),log_level="warning",access_log=False,proxy_headers=False))
        task=asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(500):
                if server.started:break
                if task.done():raise RuntimeError("server failed")
                await asyncio.sleep(.02)
            assert server.started
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",trust_env=False,timeout=10,headers={"X-Telegram-Bot-Api-Secret-Token":secret}) as client:
                path=f"/v1/webhooks/telegram/{i}"
                def payload(n):
                    return {"update_id":n,"message":{"message_id":n,"from":{"id":1000+n%100},"chat":{"id":1000+n%100,"type":"private"},"date":1700000000,"text":"synthetic"}}
                start=time.monotonic()
                async def send(n):
                    due=start+(n-1)*interval
                    await asyncio.sleep(max(0,due-time.monotonic()))
                    actual=time.monotonic()
                    response=await client.post(path,json=payload(n))
                    end=time.monotonic()
                    assert response.status_code==200 and response.json()["status"]=="accepted"
                    return (end-actual,end-due,actual-due)
                rows=await asyncio.gather(*(send(n) for n in range(1,count+1)))
                elapsed=time.monotonic()-start
                for n in range(1,count+1,max(1,count//10)):
                    response=await client.post(path,json=payload(n))
                    assert response.status_code==200 and response.json()["status"]=="duplicate"
            with psycopg.connect(admin) as c:
                keys=c.execute("SELECT event_key FROM inbox_event WHERE tenant_id=%s",(t,)).fetchall()
                assert sorted(int(k[0]) for k in keys)==list(range(1,count+1))
            drain_start=time.monotonic()
            def drain():
                n=0
                while process_pending_telegram(pool,u,t) is not None:n+=1
                return n
            assert await asyncio.to_thread(drain)==count
            with psycopg.connect(admin) as c:
                assert c.execute("SELECT count(*),count(DISTINCT idempotency_key) FROM message WHERE tenant_id=%s AND direction='inbound'",(t,)).fetchone()==(count,count)
                assert c.execute("SELECT count(*) FROM inbox_event e LEFT JOIN message m ON m.tenant_id=e.tenant_id AND m.idempotency_key=e.id::text AND m.direction='inbound' WHERE e.tenant_id=%s AND (m.id IS NULL OR e.status<>'materialized')",(t,)).fetchone()==(0,)
                assert c.execute("SELECT count(*) FROM outbox WHERE tenant_id=%s",(t,)).fetchone()==(0,)
            p95=lambda col:1000*sorted(x[col] for x in rows)[math.ceil(.95*count)-1]
            result={"count":count,"elapsed_s":elapsed,"p95_ms":p95(0),"scheduled_p95_ms":p95(1),"lag_p95_ms":p95(2),"drain_s":time.monotonic()-drain_start,"loss":0,"duplicates":0}
            print(json.dumps(result))
            assert result["p95_ms"]<500
            return result
        finally:
            server.should_exit=True
            await task

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--count",type=int,default=9000)
    p.add_argument("--interval",type=float,default=.1)
    args=p.parse_args()
    if args.count<1 or args.interval<=0:p.error("positive count and interval required")
    asyncio.run(run(args.count,args.interval))
