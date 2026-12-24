from urllib.parse import parse_qsl
from uuid import UUID
from fastapi import APIRouter,Request
from fastapi.responses import HTMLResponse,RedirectResponse,Response
from jinja2 import Environment,BaseLoader,select_autoescape
from starlette.concurrency import run_in_threadpool
from backend import browser_auth as auth

router=APIRouter()
COOKIE="__Host-gateway_session"
CSRF="__Host-gateway_csrf"
ENV=Environment(loader=BaseLoader(),autoescape=select_autoescape(default_for_string=True))
TEMPLATE=ENV.from_string("""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{{ title }}</title><link rel="stylesheet" href="/ui/style.css"></head><body>
<a href="#main">К содержанию</a><main id="main"><h1>{{ title }}</h1>
{% if error %}<p role="alert">{{ error }}</p>{% endif %}
{% if login %}<form method="post" action="/session/login"><input type="hidden" name="csrf" value="{{ csrf }}"><label>Логин <input name="login" required maxlength="128" autocomplete="username"></label><label>Пароль <input name="password" type="password" required maxlength="128" autocomplete="current-password"></label><button>Войти</button></form>
{% else %}<nav aria-label="Разделы">{% for path,label in links %}<a href="{{ path }}">{{ label }}</a>{% endfor %}</nav>
{% if tenants %}<form method="post" action="/session/tenant"><input type="hidden" name="csrf" value="{{ csrf }}"><label>Организация <select name="tenant_id">{% for tenant in tenants %}<option value="{{ tenant }}">{{ tenant }}</option>{% endfor %}</select></label><button>Выбрать</button></form>{% endif %}
{% if rows %}<table><caption>{{ title }}</caption><tbody>{% for row in rows %}<tr>{% for cell in row %}<td>{{ cell }}</td>{% endfor %}</tr>{% endfor %}</tbody></table>{% else %}<p>Нет данных для отображения.</p>{% endif %}
<form method="post" action="/session/logout"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Выйти</button></form>{% endif %}
</main></body></html>""")
LINKS=[("/ui","Обзор"),("/ui/tenants","Организации"),("/ui/accounts","Каналы Telegram"),("/ui/dialogs","Диалоги"),("/ui/queues","Очереди и доставка"),("/ui/audit","Журнал аудита")]
def secure(response):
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
    if request.headers.get("origin")!=config(request)[2]:raise auth.AuthError("Недействительный источник запроса")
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
    return secure(Response("body{font:1rem system-ui;color:#172033;background:#fff;margin:2rem}main{max-width:70rem;margin:auto}nav,label{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}a{color:#174a88}button,input,select{font:inherit;padding:.5rem}td{padding:.5rem;overflow-wrap:anywhere}table{width:100%;table-layout:fixed}:focus-visible{outline:3px solid #174a88;outline-offset:3px}",media_type="text/css"))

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
    return page(dict(LINKS)[path],links=links,csrf=request.cookies.get(CSRF,""),tenants=list(members) if path=="/ui/tenants" or tenant is None else [],rows=[])
