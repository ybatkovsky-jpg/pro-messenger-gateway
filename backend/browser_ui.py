from urllib.parse import parse_qsl,urlencode
import hashlib,hmac
from datetime import datetime
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from uuid import UUID,uuid4
from fastapi import APIRouter,Request
from fastapi.responses import HTMLResponse,RedirectResponse,Response,JSONResponse
from jinja2 import Environment,BaseLoader,select_autoescape
from starlette.concurrency import run_in_threadpool
from backend import browser_auth as auth
from backend.auth import _authorized_transaction,AccessDenied

router=APIRouter()
COOKIE="__Host-gateway_session"
CSRF="__Host-gateway_csrf"
ENV=Environment(loader=BaseLoader(),autoescape=select_autoescape(default_for_string=True))
TEMPLATE=ENV.from_string("""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{{ title }}</title><link rel="stylesheet" href="/ui/style.css"></head><body>
<a href="#main">К содержанию</a><main id="main" tabindex="-1"><h1>{{ title }}</h1>
{% if error %}<p role="alert">{{ error }}</p>{% endif %}
{% if login %}<form method="post" action="/session/login"><input type="hidden" name="csrf" value="{{ csrf }}"><label>Логин <input name="login" required maxlength="128" autocomplete="username"></label><label>Пароль <input name="password" type="password" required maxlength="128" autocomplete="current-password"></label><button>Войти</button></form>
{% else %}<nav aria-label="Разделы">{% for path,label in links %}<a href="{{ path }}">{{ label }}</a>{% endfor %}</nav>
{% if tenants %}<form method="post" action="/session/tenant"><input type="hidden" name="csrf" value="{{ csrf }}"><label>Организация <select name="tenant_id">{% for tenant in tenants %}<option value="{{ tenant }}">{{ tenant }}</option>{% endfor %}</select></label><button>Выбрать</button></form>{% endif %}
{% if queue_kinds %}<nav aria-label="Типы очередей">{% for kind in queue_kinds %}<a href="/ui/queues?kind={{ kind }}">{{ kind }}</a>{% endfor %}</nav>{% endif %}{% if rows %}<table><caption>{{ title }}</caption><tbody>{% for row in rows %}<tr>{% for cell in row %}<td>{{ cell }}</td>{% endfor %}</tr>{% endfor %}</tbody></table>{% else %}<p>Нет данных для отображения.</p>{% endif %}
{% if setup_form %}<form method="post" action="/ui/accounts/telegram"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="request_key" value="{{ request_key }}"><label>Токен Telegram <input name="token" type="password" required maxlength="150" autocomplete="off"></label><button>Подключить канал</button></form>{% endif %}
{% for account in revoke_accounts or [] %}<form method="post" action="/ui/accounts/{{ account }}/revoke"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="request_key" value="{{ revoke_keys[account] }}"><label><input type="checkbox" name="confirmation" value="revoke" required>Подтверждаю отключение канала {{ account }}</label><button>Отключить канал</button></form>{% endfor %}
{% if reply_dialog %}<form method="post" action="/ui/dialogs/{{ reply_dialog }}/messages"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="request_key" value="{{ request_key }}"><label>Ответ <textarea name="body" required maxlength="4096"></textarea></label><button>Отправить</button></form>{% endif %}
{% if replay_disabled %}<p>Повторная отправка недоступна без подтверждения отсутствия доставки.</p>{% endif %}
{% if next_url %}<p><a href="{{ next_url }}">Следующая страница</a></p>{% endif %}<form method="post" action="/session/logout"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Выйти</button></form>{% endif %}
</main></body></html>""")
LINKS=[("/ui","Обзор"),("/ui/tenants","Организации"),("/ui/accounts","Каналы Telegram"),("/ui/ai","Черновики ИИ"),("/ui/dialogs","Диалоги"),("/ui/queues","Очереди и доставка"),("/ui/audit","Журнал аудита")]
def secure(response):
    response.headers.setdefault("X-Request-ID",str(uuid4()))
    response.headers.update({"Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'","Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"})
    return response

def page(title,status=200,**kw):
    return secure(HTMLResponse(TEMPLATE.render(title=title,**kw),status_code=status))

def cookies(response,pair):
    for name,value in zip((COOKIE,CSRF),pair):
        response.set_cookie(name,value,secure=True,httponly=True,samesite="strict",path="/")
    return secure(response)

def config(request):
    return request.app.state.browser_config

async def form(request,keys):
    origins=request.headers.getlist("origin")
    if origins!=[config(request)[2]]:raise auth.AuthError("Недействительный источник запроса")
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":raise auth.AuthError("Недействительный запрос")
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>8192:raise auth.AuthError("Запрос слишком большой")
    try:
        pairs=parse_qsl(body.decode(),strict_parsing=True,keep_blank_values=True,max_num_fields=8,errors="strict")
        data=dict(pairs)
        if len(data)!=len(pairs) or set(data)!=set(keys):raise ValueError()
        return data
    except (ValueError,UnicodeError):raise auth.AuthError("Недействительный запрос") from None

@router.get("/login")
def login_page(request:Request):
    if request.cookies.get(COOKIE):
        try:
            auth.principal(config(request)[0],request.cookies.get(COOKIE))
            return secure(RedirectResponse("/ui",303))
        except auth.AuthError:pass
    pair=auth.anonymous(config(request)[0])
    return cookies(page("Вход",login=True,csrf=pair[1]),pair)

@router.post("/session/login")
async def login(request:Request):
    try:
        data=await form(request,("login","password","csrf"))
        pool,_,_,pepper=config(request)
        pair=await run_in_threadpool(auth.login,pool,request.cookies.get(COOKIE),data["csrf"],data["login"],data["password"],request.client.host if request.client else "unknown",pepper)
        return cookies(RedirectResponse("/ui",303),pair)
    except auth.AuthError as exc:
        status=429 if str(exc).startswith("Слишком") else 403
        response=page("Вход",status,login=True,error=str(exc),csrf=request.cookies.get(CSRF,""))
        if status==429:response.headers["Retry-After"]="900"
        return response

@router.post("/session/logout")
async def logout(request:Request):
    try:
        data=await form(request,("csrf",))
        await run_in_threadpool(auth.logout,config(request)[0],request.cookies.get(COOKIE),data["csrf"])
        response=RedirectResponse("/login",303)
        for name in (COOKIE,CSRF):response.delete_cookie(name,path="/",secure=True,httponly=True,samesite="strict")
        return secure(response)
    except auth.AuthError:return page("Доступ запрещён",403,error="Недействительный запрос")

@router.post("/session/tenant")
async def tenant(request:Request):
    try:
        data=await form(request,("csrf","tenant_id"))
        pair=await run_in_threadpool(auth.switch,config(request)[0],request.cookies.get(COOKIE),data["csrf"],UUID(data["tenant_id"]))
        return cookies(RedirectResponse("/ui",303),pair)
    except (auth.AuthError,ValueError):return page("Доступ запрещён",403,error="Недействительный запрос")

@router.get("/ui/style.css")
def style():
    return secure(Response("*{box-sizing:border-box}body{font:1rem system-ui;color:#172033;background:#fff;margin:clamp(.75rem,4vw,2rem)}input,select,button,textarea{max-width:100%}a,td{overflow-wrap:anywhere}main{max-width:70rem;margin:auto}nav,label{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}a{color:#174a88}button,input,select{font:inherit;padding:.5rem}td{padding:.5rem;overflow-wrap:anywhere}table{width:100%;table-layout:fixed}:focus-visible{outline:3px solid #174a88;outline-offset:3px}",media_type="text/css"))

@router.get("/ui")
@router.get("/ui/tenants")
@router.get("/ui/accounts")
@router.get("/ui/dialogs")
@router.get("/ui/queues")
@router.get("/ui/audit")
def shell(request:Request):
    try:user,tenant,members=auth.principal(config(request)[0],request.cookies.get(COOKIE))
    except auth.AuthError:return secure(RedirectResponse("/login",303))
    role=members.get(tenant)
    path=request.url.path
    if path=="/ui/audit" and role not in ("owner","admin","auditor"):return page("Доступ запрещён",403,error="Недостаточно прав")
    links=[x for x in LINKS if x[0]!="/ui/audit" or role in ("owner","admin","auditor")]
    rows=[]
    items=[]
    next_url=None
    if tenant is not None and path not in ("/ui","/ui/tenants"):
        try:
            items,next_cursor=list_page(request,user,tenant,role,path)
            rows=[list(item.values()) for item in items]
            if next_cursor:next_url=path+"?"+urlencode({**dict(request.query_params),"cursor":next_cursor})
        except ValueError:return page("Ошибка запроса",422,error="Недействительный курсор или лимит")
        except (DatabaseError,PoolTimeout):return page("Сервис недоступен",503,error="Повторите позже")
        except AccessDenied:return page("Доступ запрещён",403,error="Недостаточно прав")
    return page(dict(LINKS)[path],links=links,csrf=request.cookies.get(CSRF,""),tenants=list(members) if path=="/ui/tenants" or tenant is None else [],rows=rows,next_url=next_url,setup_form=path=="/ui/accounts" and role in ("owner","admin"),request_key=uuid4(),revoke_accounts=[x["id"] for x in items] if path=="/ui/accounts" and role in ("owner","admin") else [],revoke_keys={x["id"]:uuid4() for x in items} if path=="/ui/accounts" else {},replay_disabled=path=="/ui/queues",queue_kinds=[k for k in QUEUE_SOURCES if k!="cleanup" or role!="operator"] if path=="/ui/queues" else [])

def read_rows(pool,user,tenant,role,path,dialog=None):
    if role=="operator":
        # Membership scope is revalidated by each authorized account transaction.
        with pool.connection() as conn,conn.transaction():
            conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(user),))
            conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
            accounts=[r[0] for r in conn.execute("SELECT account_id FROM membership_account WHERE tenant_id=%s AND user_id=%s ORDER BY account_id LIMIT 100",(tenant,user)).fetchall()]
    else:accounts=[None]
    rows=[]
    for account in accounts:
        action="audit.read" if path=="/ui/audit" else "message.read"
        with _authorized_transaction(pool,user,tenant,action,account) as conn:
            queries={
              "/ui/accounts":"SELECT id,provider,external_id FROM channel_account WHERE tenant_id=%s AND (%s::uuid IS NULL OR id=%s) ORDER BY id LIMIT 50",
              "/ui/dialogs":"SELECT id,account_id,external_chat_id FROM conversation WHERE tenant_id=%s AND (%s::uuid IS NULL OR account_id=%s) ORDER BY id LIMIT 50",
              "/ui/queues":"SELECT o.message_id,o.status,o.attempts,o.next_attempt_at FROM outbox o JOIN message m ON m.tenant_id=o.tenant_id AND m.id=o.message_id WHERE o.tenant_id=%s AND (%s::uuid IS NULL OR m.account_id=%s) ORDER BY o.message_id LIMIT 50",
              "/ui/audit":"SELECT action,result,target_id,created_at FROM audit_event WHERE tenant_id=%s ORDER BY created_at DESC,id LIMIT 50",
              "detail":"SELECT direction,body,created_at FROM message WHERE tenant_id=%s AND (%s::uuid IS NULL OR account_id=%s) AND conversation_id=%s ORDER BY created_at DESC,id LIMIT 50"}
            args=(tenant,) if path=="/ui/audit" else (tenant,account,account)
            if path=="detail":
                if not conn.execute("SELECT 1 FROM conversation WHERE tenant_id=%s AND (%s::uuid IS NULL OR account_id=%s) AND id=%s",(*args,dialog)).fetchone():continue
                args=(*args,dialog)
            rows.extend(conn.execute(queries[path],args).fetchall())
    return rows[:50]

@router.get("/ui/dialogs/{dialog}")
def detail(request:Request,dialog:UUID):
    try:user,tenant,members=auth.principal(config(request)[0],request.cookies.get(COOKIE))
    except auth.AuthError:return secure(RedirectResponse("/login",303))
    if tenant is None:return secure(RedirectResponse("/ui/tenants",303))
    try:rows=read_rows(config(request)[1],user,tenant,members[tenant],"detail",dialog)
    except AccessDenied:return page("Диалог не найден",404)
    if not rows:return page("Диалог не найден",404)
    return page("История сообщений",links=[("/ui/dialogs","Диалоги")],csrf=request.cookies.get(CSRF,""),rows=rows,reply_dialog=dialog if members[tenant] in ("owner","admin","operator") else None,request_key=uuid4())



def api_response(data=None,status=200,code=None,message=None):
    rid=str(uuid4())
    payload={"request_id":rid}
    if code:payload["error"]={"code":code,"message":message,"request_id":rid}
    else:payload["data"]=data
    from fastapi.encoders import jsonable_encoder
    return secure(JSONResponse(jsonable_encoder(payload),status_code=status,headers={"X-Request-ID":rid}))

@router.get("/api/v1/ui/session")
def api_session(request:Request):
    try:user,tenant,members=auth.principal(config(request)[0],request.cookies.get(COOKIE))
    except auth.AuthError:return api_response(status=401,code="unauthenticated",message="Требуется вход")
    role=members.get(tenant)
    return api_response({"user_id":user,"tenant_id":tenant,"role":role,"permissions":["read"]+(["audit.read"] if role in ("owner","admin","auditor") else [])})


# H4a: UUID keyset for tables without creation timestamps; audit uses UUID too.
LIST_SQL={
    "/ui/accounts":("SELECT id,provider,external_id FROM channel_account WHERE tenant_id=%s AND (%s::uuid IS NULL OR id=%s) AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT %s",("id","provider","external_id")),
    "/ui/dialogs":("SELECT id,account_id,external_chat_id FROM conversation WHERE tenant_id=%s AND (%s::uuid IS NULL OR account_id=%s) AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT %s",("id","account_id","external_chat_id")),
    "/ui/queues":("SELECT o.message_id,o.status,o.attempts,o.next_attempt_at FROM outbox o JOIN message m ON m.tenant_id=o.tenant_id AND m.id=o.message_id WHERE o.tenant_id=%s AND (%s::uuid IS NULL OR m.account_id=%s) AND (%s::uuid IS NULL OR o.message_id>%s) ORDER BY o.message_id LIMIT %s",("message_id","status","attempts","next_attempt_at")),
    "/ui/audit":("SELECT id,action,result,target_id,created_at FROM audit_event WHERE tenant_id=%s AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT %s",("id","action","result","target_id","created_at")),
}

def cursor_signature(pepper,user,tenant,role,path,key):
    scope="|".join(map(str,("h4a-v1",user,tenant,role,path,key)))
    return hmac.new(pepper,scope.encode(),hashlib.sha256).hexdigest()

def decode_cursor(raw,pepper,user,tenant,role,path):
    if raw is None:return None
    if len(raw)!=101:raise ValueError("cursor")
    key,sig=raw.split(".",1)
    key=UUID(key)
    if not hmac.compare_digest(sig,cursor_signature(pepper,user,tenant,role,path,key)):raise ValueError("cursor")
    return key

def list_page(request,user,tenant,role,path):
    if role not in ("owner","admin","operator","auditor") or (path=="/ui/audit" and role=="operator"):raise AccessDenied()
    params=request.query_params
    if path in ("/ui/audit","/ui/queues"):return chronological_page(request,user,tenant,role,path)
    if set(params)-{"cursor","limit"} or any(len(params.getlist(k))!=1 for k in params):raise ValueError("parameters")
    limit=int(params.get("limit","50"))
    if not 1<=limit<=100:raise ValueError("limit")
    pool=config(request)[1]
    pepper=config(request)[3]
    after=decode_cursor(params.get("cursor"),pepper,user,tenant,role,path)
    if role=="operator":
        with pool.connection() as conn,conn.transaction():
            conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(user),))
            conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
            accounts=[r[0] for r in conn.execute("SELECT account_id FROM membership_account WHERE tenant_id=%s AND user_id=%s ORDER BY account_id",(tenant,user)).fetchall()]
    else:accounts=[None]
    query,fields=LIST_SQL[path]
    rows=[]
    for account in accounts:
        with _authorized_transaction(pool,user,tenant,"audit.read" if path=="/ui/audit" else "message.read",account) as conn:
            args=(tenant,after,after,limit+1) if path=="/ui/audit" else (tenant,account,account,after,after,limit+1)
            rows.extend(conn.execute(query,args).fetchall())
            rows=sorted(rows,key=lambda row:row[0])[:limit+1]
    next_cursor=None
    if len(rows)>limit:
        key=rows[limit-1][0]
        next_cursor=str(key)+"."+cursor_signature(pepper,user,tenant,role,path,key)
    return [dict(zip(fields,row)) for row in rows[:limit]],next_cursor

@router.get("/api/v1/ui/accounts")
@router.get("/api/v1/ui/dialogs")
@router.get("/api/v1/ui/queues")
@router.get("/api/v1/ui/audit")
def api_list(request:Request):
    try:
        user,tenant,members=auth.principal(config(request)[0],request.cookies.get(COOKIE))
        if tenant is None:return api_response(status=403,code="tenant_required",message="Выберите организацию")
        items,cursor=list_page(request,user,tenant,members.get(tenant),request.url.path.replace("/api/v1/ui","/ui",1))
        return api_response({"items":items,"next_cursor":cursor})
    except auth.AuthError:return api_response(status=401,code="unauthenticated",message="Требуется вход")
    except AccessDenied:return api_response(status=403,code="forbidden",message="Недостаточно прав")
    except ValueError:return api_response(status=422,code="invalid_page",message="Недействительный курсор или лимит")
    except (DatabaseError,PoolTimeout):return api_response(status=503,code="unavailable",message="Повторите позже")


# Queue timestamps for message-backed jobs use the immutable message creation time.
QUEUE_SOURCES={
 "inbox":("inbox_event q","q.id","q.created_at","q.account_id","q.attempts","NULL::timestamptz"),
 "outbox":("outbox q JOIN message m ON m.tenant_id=q.tenant_id AND m.id=q.message_id","q.message_id","m.created_at","m.account_id","q.attempts","q.next_attempt_at"),
 "bitrix_delivery":("bitrix_delivery q JOIN message m ON m.tenant_id=q.tenant_id AND m.id=q.message_id","q.message_id","m.created_at","m.account_id","q.attempts","q.next_attempt_at"),
 "bitrix_receipt":("bitrix_receipt q JOIN message m ON m.tenant_id=q.tenant_id AND m.id=q.message_id","q.message_id","m.created_at","m.account_id","q.attempts","q.next_attempt_at"),
 "crm_operation":("crm_operation q JOIN crm_binding b ON b.tenant_id=q.tenant_id AND b.id=q.binding_id","q.id","q.created_at","b.account_id","q.attempts","q.next_attempt_at"),
 "cleanup":("bitrix_cleanup q JOIN bitrix_installation i ON i.tenant_id=q.tenant_id AND i.id=q.installation_id","q.id","i.uninstalled_at","NULL::uuid","NULL::integer","NULL::timestamptz"),
}

def chronological_cursor(raw,pepper,user,tenant,role,scope):
    if raw is None:return None,None
    if len(raw)>200:raise ValueError("cursor")
    stamp,key,sig=raw.split("|")
    dt=datetime.fromisoformat(stamp)
    uid=UUID(key)
    if dt.tzinfo is None:raise ValueError("cursor")
    if not hmac.compare_digest(sig,cursor_signature(pepper,user,tenant,role,scope,stamp+"|"+key)):raise ValueError("cursor")
    return dt,uid

def chronological_page(request,user,tenant,role,path):
    params=request.query_params
    allowed={"cursor","limit"}|({"kind"} if path=="/ui/queues" else set())
    if set(params)-allowed or any(len(params.getlist(k))!=1 for k in params):raise ValueError("parameters")
    limit=int(params.get("limit","50"))
    if not 1<=limit<=100:raise ValueError("limit")
    kind=params.get("kind","outbox") if path=="/ui/queues" else "audit"
    if kind!="audit" and kind not in QUEUE_SOURCES:raise ValueError("kind")
    if path=="/ui/queues" and kind=="audit":raise ValueError("kind")
    if role=="operator" and kind in ("cleanup","audit"):raise AccessDenied()
    pool=config(request)[1]
    pepper=config(request)[3]
    scope=path+":"+kind
    stamp,key=chronological_cursor(params.get("cursor"),pepper,user,tenant,role,scope)
    if role=="operator":
        with pool.connection() as conn,conn.transaction():
            conn.execute("SELECT set_config('gateway.user_id',%s,true)",(str(user),))
            conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
            accounts=[r[0] for r in conn.execute("SELECT account_id FROM membership_account WHERE tenant_id=%s AND user_id=%s",(tenant,user)).fetchall()]
    else:accounts=[None]
    rows=[]
    for account in accounts:
        with _authorized_transaction(pool,user,tenant,"audit.read" if kind=="audit" else "message.read",account) as conn:
            if kind=="audit":
                query="SELECT id,created_at,action,result,target_id FROM audit_event WHERE tenant_id=%s AND (%s::timestamptz IS NULL OR (created_at,id)<(%s,%s)) ORDER BY created_at DESC,id DESC LIMIT %s"
                args=(tenant,stamp,stamp,key,limit+1)
                fields=("id","created_at","action","result","target_id")
            else:
                source,uid,ts,acct,attempts,due=QUEUE_SOURCES[kind]
                query=f"SELECT {uid},{ts},q.status,{acct},{attempts},{due} FROM {source} WHERE q.tenant_id=%s AND (%s::uuid IS NULL OR {acct}=%s) AND (%s::timestamptz IS NULL OR ({ts},{uid})<(%s,%s)) ORDER BY {ts} DESC,{uid} DESC LIMIT %s"
                args=(tenant,account,account,stamp,stamp,key,limit+1)
                fields=("id","created_at","status","account_id","attempts","next_attempt_at")
            rows.extend(conn.execute(query,args).fetchall())
            rows=sorted(rows,key=lambda row:(row[1],row[0]),reverse=True)[:limit+1]
    next_cursor=None
    if len(rows)>limit:
        uid,ts=rows[limit-1][:2]
        raw=ts.isoformat()+"|"+str(uid)
        next_cursor=raw+"|"+cursor_signature(pepper,user,tenant,role,scope,raw)
    return [dict(zip(fields,row)) for row in rows[:limit]],next_cursor


# Shared mutation boundary for JSON and HTML.
async def mutation_data(request,keys,is_json):
    if request.headers.getlist("origin")!=[config(request)[2]]:
        raise auth.AuthError("Недействительный источник запроса")
    if not is_json:
        data=await form(request,(*keys,"csrf"))
        return data,data.pop("csrf")
    import json
    if request.headers.get("content-type","").split(";")[0]!="application/json":
        raise ValueError("invalid content type")
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>32768:raise ValueError("body too large")
    def unique(pairs):
        result=dict(pairs)
        if len(result)!=len(pairs):raise ValueError("duplicate key")
        return result
    data=json.loads(body,object_pairs_hook=unique)
    if not isinstance(data,dict) or set(data)!=set(keys) or any(type(v)!=str for v in data.values()):
        raise ValueError("invalid schema")
    csrf=request.headers.getlist("x-csrf-token")
    if len(csrf)!=1:raise auth.AuthError("Недействительный CSRF")
    return data,csrf[0]

def mutation_principal(request,csrf):
    pool=config(request)[0]
    if not isinstance(csrf,str) or not csrf:raise auth.AuthError("Недействительный CSRF")
    user,tenant,members=auth.principal(pool,request.cookies.get(COOKIE),csrf)
    if tenant is None:raise AccessDenied("tenant required")
    return user,tenant,members[tenant]

@router.post("/api/v1/ui/accounts/telegram")
@router.post("/ui/accounts/telegram")
@router.post("/api/v1/ui/accounts/{object_id}/revoke")
@router.post("/ui/accounts/{object_id}/revoke")
@router.post("/api/v1/ui/dialogs/{object_id}/messages")
@router.post("/ui/dialogs/{object_id}/messages")
@router.post("/api/v1/ui/queues/{kind}/{object_id}/replay-preview")
@router.post("/ui/queues/{kind}/{object_id}/replay-preview")
@router.post("/api/v1/ui/queues/{kind}/{object_id}/replay")
@router.post("/ui/queues/{kind}/{object_id}/replay")
async def mutate(request:Request,object_id:str=None,kind:str=None):
    from backend.account_setup import setup_telegram,SetupConflict,SetupError
    from backend.account_lifecycle import revoke_account
    from backend.auth import reactive_reply,ReplyConflict
    from backend.replay import preview,confirm,ReplayUnavailable
    is_json=request.url.path.startswith("/api/")
    operation=request.url.path.rsplit("/",1)[1]
    keys={"telegram":("token","request_key"),"revoke":("request_key","confirmation"),"messages":("body","request_key"),"replay-preview":(),"replay":("confirmation","request_key","reason_code")}[operation]
    def error(status,code,message):
        return api_response(status=status,code=code,message=message) if is_json else page("Ошибка",status,error=message)
    try:
        data,csrf=await mutation_data(request,keys,is_json)
        user,tenant,role=await run_in_threadpool(mutation_principal,request,csrf)
        pool=config(request)[1]
        if operation!="messages" and role not in ("owner","admin"):raise AccessDenied()
        if operation=="messages" and role not in ("owner","admin","operator"):raise AccessDenied()
        key=UUID(data["request_key"]) if "request_key" in data else None
        obj=UUID(object_id) if object_id else None
        if operation=="telegram":
            setup=getattr(request.app.state,"telegram_setup_config",None)
            if setup is None:return error(503,"unavailable","Регистрация недоступна")
            service,ring,get_me=setup
            account,created=await run_in_threadpool(setup_telegram,pool,user,tenant,service,ring,get_me,data["token"],key,config(request)[3])
            result={"id":account};status=201 if created else 200;destination="/ui/accounts"
        elif operation=="revoke":
            if data["confirmation"]!="revoke":raise ValueError()
            await run_in_threadpool(revoke_account,pool,user,tenant,obj,key)
            result={"id":obj};status=200;destination="/ui/accounts"
        elif operation=="messages":
            def reply():
                with pool.connection() as conn,conn.transaction():
                    conn.execute("SELECT set_config('gateway.tenant_id',%s,true)",(str(tenant),))
                    row=conn.execute("SELECT account_id FROM conversation WHERE tenant_id=%s AND id=%s",(tenant,obj)).fetchone()
                if not row:raise LookupError()
                try:return reactive_reply(pool,user,tenant,row[0],obj,data["body"],key)
                except AccessDenied:raise LookupError() from None
            mid,created=await run_in_threadpool(reply)
            result={"id":mid};status=202 if created else 200;destination="/ui/dialogs/"+str(obj)
        else:
            if kind!="outbox":raise ReplayUnavailable()
            if operation=="replay-preview":await run_in_threadpool(preview,pool,user,tenant,obj,request.cookies.get(COOKIE))
            else:await run_in_threadpool(confirm,pool,user,tenant,obj,request.cookies.get(COOKIE),data["confirmation"],key,data["reason_code"])
            raise ReplayUnavailable()
        return api_response(result,status=status) if is_json else secure(RedirectResponse(destination,303))
    except auth.AuthError:return error(403,"forbidden","Недействительная сессия или CSRF")
    except LookupError:return error(404,"not_found","Объект не найден")
    except AccessDenied:return error(403,"forbidden","Недостаточно прав")
    except (SetupConflict,ReplyConflict,ReplayUnavailable):return error(409,"conflict","Операция недоступна или конфликт запроса")
    except (ValueError,SetupError):return error(422,"invalid","Недействительные данные")
    except (DatabaseError,PoolTimeout):return error(503,"unavailable","Сервис недоступен")


@router.get("/api/v1/ui/ai/{account_id}/drafts")
def ai_drafts(request:Request,account_id:str):
    try:
        user,tenant,members=auth.principal(config(request)[0],request.cookies.get(COOKIE))
        if tenant is None:raise AccessDenied()
        account=UUID(account_id)
        with _authorized_transaction(config(request)[1],user,tenant,"message.read",account) as conn:
            rows=conn.execute("""SELECT d.id,d.version,d.body,d.body_hash,r.conversation_id,v.decision
                FROM ai_draft d JOIN ai_run r ON r.tenant_id=d.tenant_id AND r.id=d.run_id
                LEFT JOIN ai_review v ON v.tenant_id=d.tenant_id AND v.draft_id=d.id
                WHERE d.tenant_id=%s AND r.account_id=%s ORDER BY d.created_at DESC,d.id LIMIT 100""",(tenant,account)).fetchall()
        return api_response({"items":[dict(zip(("id","version","body","body_hash","conversation_id","decision"),row)) for row in rows]})
    except auth.AuthError:return api_response(status=401,code="unauthenticated",message="Требуется вход")
    except AccessDenied:return api_response(status=403,code="forbidden",message="Недостаточно прав")
    except ValueError:return api_response(status=422,code="invalid",message="Недействительные данные")
    except (DatabaseError,PoolTimeout):return api_response(status=503,code="unavailable",message="Сервис недоступен")

@router.post("/ui/ai/{account_id}/{object_id}/{operation}")
@router.post("/api/v1/ui/ai/{account_id}/{object_id}/{operation}")
async def ai_mutate(request:Request,account_id:str,object_id:str,operation:str):
    from backend.ai_review import review,edit_draft,set_control
    from backend.ai_agent import AgentDenied
    keys={"approve":("body_hash","request_key"),"reject":("body_hash","request_key"),"edit":("body",),"handoff":("enabled",),"opt-out":("enabled",)}
    is_json=request.url.path.startswith("/api/")
    if operation not in keys:return api_response(status=404,code="not_found",message="Операция не найдена")
    try:
        data,csrf=await mutation_data(request,keys[operation],is_json)
        user,tenant,role=await run_in_threadpool(mutation_principal,request,csrf)
        if role not in ("owner","admin","operator"):raise AccessDenied()
        pool=config(request)[1]
        account,obj=UUID(account_id),UUID(object_id)
        if operation in ("approve","reject"):
            mid,created=await run_in_threadpool(review,pool,user,tenant,account,obj,data["body_hash"],UUID(data["request_key"]),"approved" if operation=="approve" else "rejected")
            return api_response({"message_id":mid,"created":created}) if is_json else secure(RedirectResponse("/ui/ai?account="+str(account),303))
        if operation=="edit":
            draft,digest=await run_in_threadpool(edit_draft,pool,user,tenant,account,obj,data["body"])
            return api_response({"id":draft,"body_hash":digest},status=201) if is_json else secure(RedirectResponse("/ui/ai?account="+str(account),303))
        if data["enabled"] not in ("true","false"):raise ValueError()
        await run_in_threadpool(set_control,pool,user,tenant,account,obj,**{("handoff" if operation=="handoff" else "opt_out"):data["enabled"]=="true"})
        return api_response({"updated":True}) if is_json else secure(RedirectResponse("/ui/ai?account="+str(account),303))
    except (auth.AuthError,AccessDenied):return api_response(status=403,code="forbidden",message="Недостаточно прав")
    except AgentDenied:return api_response(status=409,code="conflict",message="Операция недоступна")
    except ValueError:return api_response(status=422,code="invalid",message="Недействительные данные")
    except (DatabaseError,PoolTimeout):return api_response(status=503,code="unavailable",message="Сервис недоступен")


AI_TEMPLATE=ENV.from_string("""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Черновики ИИ</title><link rel="stylesheet" href="/ui/style.css"></head><body><main><h1>Черновики ИИ</h1><a href="/ui">Обзор</a><p>Ответ отправляется только после явного одобрения сотрудником.</p>
<form method="get" action="/ui/ai"><label>Канал <select name="account" required>{% for a in accounts %}<option value="{{ a }}" {% if a==account %}selected{% endif %}>{{ a }}</option>{% endfor %}</select></label><button>Показать</button></form>
{% for d in drafts %}<article><h2>Версия {{ d.version }}</h2><p>{{ d.body }}</p><p>Диалог: {{ d.conversation }}</p><p>{{ d.decision or "Ожидает проверки" }}</p>
{% if writable and not d.decision %}{% for op,label in [("approve","Одобрить и отправить"),("reject","Отклонить")] %}<form method="post" action="/ui/ai/{{ account }}/{{ d.id }}/{{ op }}"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="body_hash" value="{{ d.digest }}"><input type="hidden" name="request_key" value="{{ d.keys[op] }}"><button>{{ label }}</button></form>{% endfor %}
<form method="post" action="/ui/ai/{{ account }}/{{ d.id }}/edit"><input type="hidden" name="csrf" value="{{ csrf }}"><label>Новая версия <textarea name="body" required maxlength="4096">{{ d.body }}</textarea></label><button>Сохранить без отправки</button></form>{% endif %}
{% if writable %}{% for op,label in [("handoff","Передача сотруднику"),("opt-out","Блокировка ИИ")] %}<form method="post" action="/ui/ai/{{ account }}/{{ d.conversation }}/{{ op }}"><input type="hidden" name="csrf" value="{{ csrf }}"><label>{{ label }} <select name="enabled"><option value="true">Включить</option><option value="false">Выключить</option></select></label><button>Применить</button></form>{% endfor %}{% endif %}</article>{% else %}<p>Нет черновиков.</p>{% endfor %}</main></body></html>""")

@router.get("/ui/ai")
def ai_page(request:Request):
    try:
        user,tenant,members=auth.principal(config(request)[0],request.cookies.get(COOKIE))
        if tenant is None:return secure(RedirectResponse("/ui/tenants",303))
        role=members.get(tenant)
        accounts=[row[0] for row in read_rows(config(request)[1],user,tenant,role,"/ui/accounts")]
        raw=request.query_params.get("account")
        account=UUID(raw) if raw else (accounts[0] if accounts else None)
        drafts=[]
        if account is not None:
            with _authorized_transaction(config(request)[1],user,tenant,"message.read",account) as conn:
                rows=conn.execute("""SELECT d.id,d.version,d.body,d.body_hash,r.conversation_id,v.decision
                    FROM ai_draft d JOIN ai_run r ON r.tenant_id=d.tenant_id AND r.id=d.run_id
                    LEFT JOIN ai_review v ON v.tenant_id=d.tenant_id AND v.draft_id=d.id
                    WHERE d.tenant_id=%s AND r.account_id=%s AND NOT EXISTS
                    (SELECT 1 FROM ai_draft n WHERE n.tenant_id=d.tenant_id AND n.run_id=d.run_id AND n.version>d.version)
                    ORDER BY d.created_at DESC,d.id LIMIT 100""",(tenant,account)).fetchall()
                drafts=[dict(zip(("id","version","body","digest","conversation","decision"),row),keys={"approve":uuid4(),"reject":uuid4()}) for row in rows]
        return secure(HTMLResponse(AI_TEMPLATE.render(accounts=accounts,account=account,drafts=drafts,writable=role in ("owner","admin","operator"),csrf=request.cookies.get(CSRF,""))))
    except auth.AuthError:return secure(RedirectResponse("/login",303))
    except AccessDenied:return page("Доступ запрещён",403,error="Недостаточно прав")
    except ValueError:return page("Ошибка",422,error="Недействительные данные")
    except (DatabaseError,PoolTimeout):return page("Сервис недоступен",503,error="Повторите позже")
