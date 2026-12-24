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
