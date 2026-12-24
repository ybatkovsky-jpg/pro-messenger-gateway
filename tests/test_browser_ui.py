from fastapi.testclient import TestClient
from backend.main import create_app
from backend import browser_auth as auth
from backend.browser_ui import page

def test_browser_http_boundary(monkeypatch):
    monkeypatch.setattr(auth,"anonymous",lambda pool:("a"*43,"b"*43))
    seen=[]
    def login(pool,token,csrf,name,password,ip,pepper):
        seen.append(ip)
        return "c"*43,"d"*43
    monkeypatch.setattr(auth,"login",login)
    app=create_app(browser_config=(None,None,"https://testserver",b"pepper"))
    with TestClient(app,base_url="https://testserver") as client:
        response=client.get("/login")
        assert response.status_code==200
        assert "Вход" in response.text
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert all("Secure" in c and "HttpOnly" in c and "SameSite=strict" in c for c in response.headers.get_list("set-cookie"))
        data={"login":"test","password":"test","csrf":"b"*43}
        assert client.post("/session/login",data=data).status_code==403
        assert client.post("/session/login",data=data,headers={"Origin":"https://evil.example"}).status_code==403
        response=client.post("/session/login",data=data,headers={"Origin":"https://testserver","X-Forwarded-For":"1.2.3.4"},follow_redirects=False)
        assert response.status_code==303 and response.headers["location"]=="/ui"
        assert seen==["testclient"]
        assert client.post("/session/login",data={**data,"next":"https://evil.example"},headers={"Origin":"https://testserver"}).status_code==403

def test_browser_template_escape():
    response=page("История",rows=[("<script>alert(1)</script>",)])
    assert b"<script>" not in response.body
    assert b"&lt;script&gt;" in response.body

def test_browser_disabled_default():
    assert TestClient(create_app()).get("/login").status_code==404


import pytest
from uuid import uuid4

@pytest.mark.parametrize("role",["owner","admin","operator","auditor","service"])
@pytest.mark.parametrize("section",["accounts","dialogs","queues","audit"])
@pytest.mark.parametrize("prefix",["/ui","/api/v1/ui"])
def test_browser_read_role_boundary(monkeypatch,role,section,prefix):
    from backend import browser_ui
    user,tenant=uuid4(),uuid4()
    def principal(*args):
        if role=="service":raise auth.AuthError("Доступ запрещён")
        return user,tenant,{tenant:role}
    monkeypatch.setattr(auth,"principal",principal)
    def fake_page(request,u,t,r,path):
        assert (u,t,r)==(user,tenant,role)
        if role=="operator" and path=="/ui/audit":
            raise browser_ui.AccessDenied()
        return [],None
    monkeypatch.setattr(browser_ui,"list_page",fake_page)
    client=TestClient(create_app(browser_config=(None,None,"https://testserver",b"pepper")),base_url="https://testserver")
    response=client.get(prefix+"/"+section,follow_redirects=False)
    expected=(401 if prefix.startswith("/api") else 303) if role=="service" else (403 if role=="operator" and section=="audit" else 200)
    assert response.status_code==expected
    if prefix.startswith("/api"):
        payload=response.json()
        assert payload["request_id"]==response.headers["X-Request-ID"]
        if expected!=200:assert payload["error"]["request_id"]==payload["request_id"]

def test_accessibility_static(monkeypatch):
    monkeypatch.setattr(auth,"anonymous",lambda pool:("a"*43,"b"*43))
    client=TestClient(create_app(browser_config=(None,None,"https://testserver",b"pepper")),base_url="https://testserver")
    html=client.get("/login").text
    assert 'lang="ru"' in html
    assert 'href="#main"' in html and 'id="main" tabindex="-1"' in html
    assert '<label>Логин' in html and '<label>Пароль' in html
    assert 'name="viewport"' in html
    css=client.get("/ui/style.css").text
    assert ':focus-visible' in css and 'max-width:100%' in css


@pytest.mark.parametrize("route",["accounts/telegram","accounts/"+str(uuid4())+"/revoke","dialogs/"+str(uuid4())+"/messages","queues/outbox/"+str(uuid4())+"/replay-preview","queues/outbox/"+str(uuid4())+"/replay"])
@pytest.mark.parametrize("prefix",["/ui/","/api/v1/ui/"])
def test_mutations_reject_foreign_origin(route,prefix):
    client=TestClient(create_app(browser_config=(None,None,"https://testserver",b"pepper")),base_url="https://testserver")
    response=client.post(prefix+route,json={},headers={"Origin":"https://evil.example"})
    assert response.status_code==403
    if prefix.startswith("/api"):
        assert response.json()["request_id"]==response.headers["X-Request-ID"]

def test_mutation_duplicate_json():
    client=TestClient(create_app(browser_config=(None,None,"https://testserver",b"pepper")),base_url="https://testserver")
    response=client.post("/api/v1/ui/accounts/telegram",content='{"token":"a","token":"b","request_key":"x"}',headers={"Origin":"https://testserver","Content-Type":"application/json","X-CSRF-Token":"x"})
    assert response.status_code==422


def test_mutation_forms_escape_and_csrf():
    account=uuid4()
    response=page("Каналы",csrf="csrf-test",setup_form=True,request_key=uuid4(),revoke_accounts=[account],revoke_keys={account:uuid4()},reply_dialog=uuid4(),replay_disabled=True)
    html=response.body.decode()
    assert 'type="password"' in html
    assert html.count('name="csrf" value="csrf-test"')==4
    assert 'name="confirmation" value="revoke" required' in html
    assert 'name="body" required maxlength="4096"' in html
    assert "Повторная отправка недоступна" in html


def test_trusted_host_boundary():
    app=create_app(browser_config=(None,None,"https://testserver",b"pepper"))
    client=TestClient(app,base_url="https://testserver")
    assert client.get("/health").status_code==200
    assert client.get("/health",headers={"Host":"evil.example","X-Forwarded-Host":"testserver"}).status_code==400

def test_mutation_principal_passes_csrf(monkeypatch):
    from backend.browser_ui import mutation_principal
    from types import SimpleNamespace
    user,tenant=uuid4(),uuid4()
    def principal(pool,token,csrf=None):
        assert token=="session" and csrf=="proof"
        return user,tenant,{tenant:"owner"}
    monkeypatch.setattr(auth,"principal",principal)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(browser_config=(None,None,"https://testserver",b"pepper"))),cookies={"__Host-gateway_session":"session"})
    assert mutation_principal(request,"proof")== (user,tenant,"owner")
