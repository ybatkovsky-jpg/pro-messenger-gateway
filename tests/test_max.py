import copy
import httpx
import pytest
from backend.connectors.max import MaxClient,normalize

def update():
    return {"update_type":"message_created","message":{"body":{"mid":"mid.123","text":"hello"},"sender":{"user_id":12,"is_bot":False},"recipient":{"chat_id":34},"timestamp":1700000000000}}

def test_normalize():
    assert normalize(update(),99)[:4]==("message_created:mid.123","mid.123","12","34")

@pytest.mark.parametrize("kind",["bot_started","message_removed","message_edited"])
def test_ignore_event(kind):
    p=update();p["update_type"]=kind
    assert normalize(p,99) is None

def test_ignore_self_and_bot():
    assert normalize(update(),12) is None
    p=update();p["message"]["sender"]["is_bot"]=True
    assert normalize(p,99) is None

@pytest.mark.parametrize("mid",[None,"","a b",123,"я","x"*513])
def test_bad_mid(mid):
    p=update();p["message"]["body"]["mid"]=mid
    with pytest.raises(ValueError):normalize(p,99)

@pytest.mark.parametrize("status,outcome",[(400,"failed"),(401,"failed"),(403,"failed"),(429,"uncertain"),(500,"uncertain"),(503,"uncertain")])
def test_error_policy(status,outcome):
    c=MaxClient(httpx.MockTransport(lambda req:httpx.Response(status,json={})))
    assert c.send_message("test-token","34","hello").outcome==outcome

def test_accepted():
    def handler(req):
        assert req.url.host=="platform-api2.max.ru"
        assert req.headers["Authorization"]=="test-token"
        assert req.url.params["chat_id"]=="34"
        return httpx.Response(200,json={"message":{"body":{"mid":"mid.123"}}})
    result=MaxClient(httpx.MockTransport(handler)).send_message("test-token","34","hello")
    assert result.outcome=="accepted" and result.provider_message_id=="mid.123"

def test_malformed_success():
    c=MaxClient(httpx.MockTransport(lambda req:httpx.Response(200,json={"message":{"body":{"mid":""}}})))
    assert c.send_message("test-token","34","hello").outcome=="uncertain"

def test_timeout():
    def handler(req):raise httpx.ReadTimeout("mock")
    assert MaxClient(httpx.MockTransport(handler)).send_message("test-token","34","hello").outcome=="uncertain"

def test_live_disabled():
    with pytest.raises(ValueError):MaxClient(None)
