import json
from uuid import uuid4
import httpx
import pytest
from backend.connectors.crm import CRMClient,CRMError

TOKEN="secret-test-token"
DOMAIN="example.bitrix24.ru"

def make(handler,scopes=("crm",),**kw):
    return CRMClient(DOMAIN,TOKEN,scopes,httpx.MockTransport(handler),**kw)

@pytest.mark.parametrize("entity,fields",[("contact",{"name":"Real name"}),("deal",{"title":"Project","contactsId":[12]}),("lead",{"title":"Inquiry"})])
def test_crm_contract(entity,fields):
    key=uuid4()
    calls=[]
    def handler(req):
        assert req.method=="POST"
        assert req.headers["authorization"]=="Bearer "+TOKEN
        assert req.url.host==DOMAIN and not req.url.query
        action=req.url.path.split(".")[-1]
        assert req.url.path==f"/rest/api/crm.{entity}.{action}"
        data=json.loads(req.content)
        calls.append(action)
        item={"id":12,"originatorId":"pro_gateway","originId":str(key)}
        if action=="list":
            assert data=={"select":["id","originatorId","originId"],"filter":[["originatorId","=","pro_gateway"],["originId","=",str(key)]],"order":{"id":"ASC"},"pagination":{"limit":50,"offset":0}}
            result={"items":[item]}
        elif action=="get":
            assert data=={"id":12,"select":["id","originatorId","originId"]}
            result={"item":item}
        elif action=="add":
            assert data=={"fields":{**fields,"originatorId":"pro_gateway","originId":str(key)}}
            result={"id":12}
        else:
            assert data=={"id":12,"fields":{k:v for k,v in fields.items() if k!="contactsId"}}
            result={"result":True}
        return httpx.Response(200,json={"result":result})
    client=make(handler,allow_lead=entity=="lead")
    assert client.find(entity,key)==[12]
    assert client.create(entity,key,fields)==12
    assert client.get(entity,12)["id"]==12
    assert client.update(entity,12,{k:v for k,v in fields.items() if k!="contactsId"})
    assert calls==["list","add","get","update"]

@pytest.mark.parametrize("status,read,write",[(429,"retry","uncertain"),(503,"retry","uncertain"),(408,"retry","uncertain"),(401,"denied","denied"),(403,"denied","denied"),(400,"failed","failed"),(302,"retry","uncertain"),(200,"retry","uncertain")])
def test_crm_errors(status,read,write,caplog):
    calls=[]
    def handler(req):
        calls.append(req)
        return httpx.Response(status,headers={"Retry-After":"999999"},json={"error":TOKEN,"message":TOKEN})
    client=make(handler)
    for operation,outcome in [(lambda:client.get("contact",1),read),(lambda:client.create("contact",uuid4(),{"name":"Actual"}),write)]:
        with pytest.raises(CRMError) as err:operation()
        assert err.value.outcome==outcome
        assert TOKEN not in str(err.value)
        assert err.value.retry_after==(86400 if status==429 else 0)
    assert len(calls)==2
    assert TOKEN not in caplog.text

@pytest.mark.parametrize("action",["get","create"])
def test_crm_timeout(action,caplog):
    calls=[]
    def handler(req):
        calls.append(req)
        raise httpx.ReadTimeout(TOKEN,request=req)
    client=make(handler)
    with pytest.raises(CRMError) as err:
        if action=="get":client.get("contact",1)
        else:client.create("contact",uuid4(),{"name":"Actual"})
    assert err.value.outcome==("retry" if action=="get" else "uncertain")
    assert len(calls)==1 and TOKEN not in str(err.value) and TOKEN not in caplog.text

def test_crm_scope_and_allowlist():
    def forbidden(req):pytest.fail("unexpected HTTP")
    with pytest.raises(CRMError) as err:make(forbidden,()).get("contact",1)
    assert err.value.outcome=="denied"
    client=make(forbidden)
    for entity in ("lead","company","contact.delete"):
        with pytest.raises(ValueError):client.get(entity,1)
    for fields in ({},{"phone":"123"},{"name":" "},{"originId":"fake"}):
        with pytest.raises(ValueError):client.create("contact",uuid4(),fields)
    with pytest.raises(ValueError):client.update("deal",1,{"contactsId":[1]})

def test_crm_pagination():
    key=uuid4()
    offsets=[]
    def handler(req):
        offset=json.loads(req.content)["pagination"]["offset"]
        offsets.append(offset)
        items=[{"id":i+1,"originatorId":"pro_gateway","originId":str(key)} for i in range(offset, min(offset+50,51))]
        return httpx.Response(200,json={"result":{"items":items}})
    assert make(handler).find("contact",key)==list(range(1,52))
    assert offsets==[0,50]

def test_crm_empty_visible_search():
    client=make(lambda req:httpx.Response(200,json={"result":{"items":[]}}))
    assert client.find("contact",uuid4())==[]

@pytest.mark.parametrize("result",[{"id":True},{"id":0},{"id":"1"},{"result":False},{}])
def test_crm_malformed_create(result):
    client=make(lambda req:httpx.Response(200,json={"result":result}))
    with pytest.raises(CRMError) as err:client.create("contact",uuid4(),{"lastName":"Actual"})
    assert err.value.outcome=="uncertain"
