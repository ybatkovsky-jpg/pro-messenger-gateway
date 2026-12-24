import json
from datetime import datetime,timezone,timedelta
from uuid import uuid4
from urllib.parse import urlsplit
from backend.auth import _authorized_transaction
from backend.audit import _append
from backend.connectors.bitrix import BitrixError,refresh_if_needed

def bind_line(pool,user,tenant,installation,line,account):
    if type(line)!=int or not 0<line<2**63:
        raise BitrixError("invalid line")
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        if not conn.execute("SELECT 1 FROM bitrix_installation WHERE tenant_id=%s AND id=%s AND status='active' FOR SHARE",(tenant,installation)).fetchone():
            raise BitrixError("installation unavailable")
        if not conn.execute("SELECT 1 FROM channel_account WHERE tenant_id=%s AND id=%s AND provider='telegram'",(tenant,account)).fetchone():
            raise BitrixError("account unavailable")
        connector="pro_gateway_"+account.hex
        row=conn.execute("""INSERT INTO bitrix_line(tenant_id,id,installation_id,line_id,connector_id,account_id)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (tenant_id,installation_id,account_id) DO NOTHING RETURNING id""",(tenant,uuid4(),installation,line,connector,account)).fetchone()
        if not row:
            existing=conn.execute("SELECT id,line_id,enabled FROM bitrix_line WHERE tenant_id=%s AND installation_id=%s AND account_id=%s",(tenant,installation,account)).fetchone()
            if existing[1]!=line or not existing[2]:
                raise BitrixError("binding conflict")
            return existing[0]
        _append(conn,user,tenant,"account.manage",row[0])
        return row[0]

def _token(pool,user,tenant,installation,ring,client):
    refresh_if_needed(pool,user,tenant,installation,ring,client)
    with _authorized_transaction(pool,user,tenant,"credential.read") as conn:
        row=conn.execute("SELECT domain,member_id,client_id,status,expires_at,refresh_reservation,key_version,nonce,ciphertext FROM bitrix_installation WHERE tenant_id=%s AND id=%s",(tenant,installation)).fetchone()
        if not row or row[:4]!=(client.domain,client.member_id,client.client_id,"active") or row[5] is not None or row[4]<=datetime.now(timezone.utc)+timedelta(seconds=60):
            raise BitrixError("installation unavailable")
        token=json.loads(ring.decrypt(tenant,installation,"bitrix24",*row[6:]))["access_token"]
        _append(conn,user,tenant,"credential.read",installation)
        return token,bytes(row[7])

def _pages(client,token):
    seen=set()
    for offset in range(0,50000,50):
        page=client.rest("imopenlines.config.list.get",token,{"PARAMS":{"order":{"ID":"ASC"},"limit":50,"offset":offset}})
        if not isinstance(page,list) or len(page)>50:
            raise BitrixError("invalid line list")
        for item in page:
            if not isinstance(item,dict) or not str(item.get("ID","")).isdigit() or str(item["ID"]) in seen:
                raise BitrixError("invalid line list")
            seen.add(str(item["ID"]))
            yield item
        if len(page)<50:
            return
    raise BitrixError("line pagination limit")

def list_lines(pool,user,service,tenant,installation,ring,client):
    # Portal discovery is not a binding operation; disabled bindings are not returned as local routes.
    with _authorized_transaction(pool,user,tenant,"account.manage"):
        pass
    token,_=_token(pool,service,tenant,installation,ring,client)
    return list(_pages(client,token))

def set_binding_enabled(pool,user,tenant,binding,enabled):
    if type(enabled)!=bool:
        raise BitrixError("invalid enabled flag")
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        if not conn.execute("SELECT 1 FROM bitrix_installation i JOIN bitrix_line b ON b.tenant_id=i.tenant_id AND b.installation_id=i.id WHERE b.tenant_id=%s AND b.id=%s AND i.status='active' FOR SHARE OF i",(tenant,binding)).fetchone():
            raise BitrixError("installation unavailable")
        changed=conn.execute("UPDATE bitrix_line SET enabled=%s,active=false,provisioning_reservation=NULL WHERE tenant_id=%s AND id=%s RETURNING id",(enabled,tenant,binding)).fetchone()
        if not changed:
            raise BitrixError("binding unavailable")
        _append(conn,user,tenant,"account.manage",binding)

def configure_line(pool,user,service,tenant,binding,ring,client,placement_url,icon):
    parsed=urlsplit(placement_url)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise BitrixError("invalid placement URL")
    reservation=uuid4()
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        row=conn.execute("SELECT installation_id,line_id,connector_id,account_id FROM bitrix_line WHERE tenant_id=%s AND id=%s AND enabled AND provisioning_reservation IS NULL FOR UPDATE",(tenant,binding)).fetchone()
        if not row:
            raise BitrixError("binding unavailable")
        installation,line,connector,account=row
        conn.execute("UPDATE bitrix_line SET active=false,provisioning_reservation=%s WHERE tenant_id=%s AND id=%s",(reservation,tenant,binding))
    try:
        token,nonce=_token(pool,service,tenant,installation,ring,client)
        lines=_pages(client,token)
        if not any(str(x["ID"])==str(line) for x in lines):
            raise BitrixError("line unavailable")
        result=client.rest("imconnector.register",token,{"ID":connector,"NAME":"PRO Gateway Telegram","ICON":icon,"PLACEMENT_HANDLER":placement_url,"CHAT_GROUP":True,"NEWSLETTER":False,"DEL_EXTERNAL_MESSAGES":False,"EDIT_INTERNAL_MESSAGES":False,"DEL_INTERNAL_MESSAGES":False,"NEED_SYSTEM_MESSAGES":False})
        if not isinstance(result,dict) or result.get("result") is not True:
            raise BitrixError("registration failed")
        params={"CONNECTOR":connector,"LINE":line}
        if client.rest("imconnector.activate",token,{**params,"ACTIVE":"1"}) is not True:
            raise BitrixError("activation failed")
        if client.rest("imconnector.connector.data.set",token,{**params,"DATA":{"ID":str(account),"NAME":"PRO Gateway Telegram"}}) is not True:
            raise BitrixError("configuration failed")
        status=client.rest("imconnector.status",token,params)
        if not isinstance(status,dict) or str(status.get("LINE"))!=str(line) or status.get("CONNECTOR")!=connector or status.get("STATUS") is not True or status.get("CONFIGURED") is not True or status.get("ERROR") is not False:
            raise BitrixError("connector not ready")
        with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
            changed=conn.execute("""UPDATE bitrix_line b SET active=true,provisioning_reservation=NULL FROM bitrix_installation i
                WHERE b.tenant_id=%s AND b.id=%s AND b.installation_id=i.id AND b.tenant_id=i.tenant_id
                AND b.enabled AND b.provisioning_reservation=%s AND i.status='active' AND i.refresh_reservation IS NULL AND i.nonce=%s
                AND b.installation_id=%s AND b.line_id=%s AND b.connector_id=%s AND b.account_id=%s RETURNING b.id""",(tenant,binding,reservation,nonce,*row)).fetchone()
            if not changed:
                raise BitrixError("binding changed")
            _append(conn,user,tenant,"account.manage",binding)
        return True
    finally:
        with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
            conn.execute("UPDATE bitrix_line SET provisioning_reservation=NULL WHERE tenant_id=%s AND id=%s AND provisioning_reservation=%s",(tenant,binding,reservation))
