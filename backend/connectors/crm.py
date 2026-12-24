"""REST 3.0 CRM adapter; no automatic retries or synchronization."""
import re
import logging
from uuid import UUID
import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

class CRMError(Exception):
    def __init__(self,outcome,retry_after=0):
        super().__init__("CRM request "+outcome)
        self.outcome=outcome
        self.retry_after=retry_after

def _id(value):
    if type(value) is not int or not 0<value<2**63:
        raise ValueError("invalid CRM id")
    return value

class CRMClient:
    def __init__(self,domain,token,scopes,transport,*,allow_lead=False):
        if not isinstance(domain,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.bitrix24\.(ru|com|de|eu|kz|by|ua)",domain):
            raise ValueError("invalid portal")
        if not isinstance(token,str) or not re.fullmatch(r"[!-~]{1,8192}",token):
            raise ValueError("invalid credential")
        if transport is None:
            raise ValueError("explicit transport required")
        self._domain=domain
        self._token=token
        self._scopes=frozenset(scopes.split(",") if isinstance(scopes,str) else scopes)
        self._transport=transport
        self._entities={"contact","deal"}|({"lead"} if allow_lead is True else set())

    def _call(self,entity,action,payload):
        if entity not in self._entities or action not in {"list","get","add","update"}:
            raise ValueError("unsupported CRM method")
        if "crm" not in self._scopes:
            raise CRMError("denied")
        read=action in {"list","get"}
        ambiguous="retry" if read else "uncertain"
        try:
            with httpx.Client(transport=self._transport,timeout=10,follow_redirects=False,trust_env=False) as client:
                response=client.post(f"https://{self._domain}/rest/api/crm.{entity}.{action}",headers={"Authorization":"Bearer "+self._token},json=payload)
        except Exception:
            raise CRMError(ambiguous) from None
        status=response.status_code
        if status in (401,403):
            raise CRMError("denied")
        if status==429:
            delay=response.headers.get("Retry-After","")
            raise CRMError(ambiguous,min(86400,int(delay)) if re.fullmatch(r"[0-9]{1,9}",delay) else 0)
        if status>=500 or status==408:
            raise CRMError(ambiguous)
        if 400<=status<500:
            raise CRMError("failed")
        try:
            data=response.json()
            if status!=200 or not isinstance(data,dict) or "error" in data or not isinstance(data.get("result"),dict):
                raise ValueError()
            result=data["result"]
            if action=="list":
                items=result["items"]
                if not isinstance(items,list) or len(items)>50:raise ValueError()
                for item in items:
                    if not isinstance(item,dict):raise ValueError()
                    _id(item["id"])
                return items
            if action=="get":
                item=result["item"]
                if not isinstance(item,dict) or _id(item["id"])!=payload["id"]:raise ValueError()
                return item
            if action=="add":return _id(result["id"])
            if result["result"] is not True:raise ValueError()
            return True
        except Exception:
            raise CRMError(ambiguous) from None

    def find(self,entity,origin_key):
        """Return visible exact matches only; empty is not proof of absence."""
        key=str(UUID(str(origin_key)))
        found=[]
        seen=set()
        for page in range(100):
            items=self._call(entity,"list",{"select":["id","originatorId","originId"],"filter":[["originatorId","=","pro_gateway"],["originId","=",key]],"order":{"id":"ASC"},"pagination":{"limit":50,"offset":page*50}})
            for item in items:
                if item.get("originatorId")!="pro_gateway" or item.get("originId")!=key or item["id"] in seen:
                    raise CRMError("retry")
                seen.add(item["id"])
                found.append(item["id"])
            if len(items)<50:return found
        raise CRMError("retry")

    def get(self,entity,entity_id):
        return self._call(entity,"get",{"id":_id(entity_id),"select":["id","originatorId","originId"]})

    def _fields(self,entity,fields,create):
        if entity not in self._entities or not isinstance(fields,dict) or not fields:
            raise ValueError("invalid CRM fields")
        allowed={"name","lastName"} if entity=="contact" else {"title"}
        if create and entity!="contact":allowed.add("contactsId")
        if set(fields)-allowed:raise ValueError("unsupported CRM fields")
        for key,value in fields.items():
            if key=="contactsId":
                if not isinstance(value,list) or not value:raise ValueError("invalid contacts")
                for x in value:_id(x)
            elif not isinstance(value,str) or not value.strip() or len(value)>255 or "\x00" in value:
                raise ValueError("invalid CRM text")
        if create and not (set(fields)&({"name","lastName"} if entity=="contact" else {"title"})):
            raise ValueError("required CRM text missing")
        return dict(fields)

    def create(self,entity,origin_key,fields):
        data=self._fields(entity,fields,True)
        data.update(originatorId="pro_gateway",originId=str(UUID(str(origin_key))))
        return self._call(entity,"add",{"fields":data})

    def update(self,entity,entity_id,fields):
        return self._call(entity,"update",{"id":_id(entity_id),"fields":self._fields(entity,fields,False)})
