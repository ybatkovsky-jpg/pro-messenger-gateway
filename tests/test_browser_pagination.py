from uuid import uuid4
from types import SimpleNamespace
import pytest
from starlette.datastructures import QueryParams
from backend.browser_ui import cursor_signature,decode_cursor,list_page

@pytest.mark.parametrize("path",["/ui/accounts","/ui/dialogs","/ui/queues","/ui/audit"])
def test_cursor_scope(path):
    user,tenant,key=uuid4(),uuid4(),uuid4()
    pepper=b"test-key"
    raw=str(key)+"."+cursor_signature(pepper,user,tenant,"owner",path,key)
    assert decode_cursor(raw,pepper,user,tenant,"owner",path)==key
    for args in [(uuid4(),tenant,"owner",path),(user,uuid4(),"owner",path),(user,tenant,"admin",path),(user,tenant,"owner",path+"/other")]:
        with pytest.raises(ValueError):decode_cursor(raw,pepper,*args)
    with pytest.raises(ValueError):decode_cursor(raw[:-1]+("0" if raw[-1]!="0" else "1"),pepper,user,tenant,"owner",path)
    with pytest.raises(ValueError):decode_cursor("invalid",pepper,user,tenant,"owner",path)

@pytest.mark.parametrize("query",["limit=0","limit=101","limit=-1","limit=x","limit=1&limit=2","extra=1"])
def test_invalid_limit(query):
    request=SimpleNamespace(query_params=QueryParams(query))
    with pytest.raises(ValueError):list_page(request,uuid4(),uuid4(),"owner","/ui/accounts")
