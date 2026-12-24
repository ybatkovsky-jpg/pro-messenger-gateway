import base64
import json
import os
from uuid import UUID
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from backend.auth import _authorized_transaction
from backend.audit import _append

class CredentialError(ValueError):
    pass

def _aad(tenant,account,provider,version):
    return json.dumps(["gateway-credential-v1",str(UUID(str(tenant))),str(UUID(str(account))),provider,version],separators=(",",":")).encode()

class Keyring:
    def __init__(self,keys,current):
        if current not in keys or any(type(v)!=int or v<=0 or len(k)!=32 for v,k in keys.items()):
            raise CredentialError("invalid key configuration")
        self._keys=dict(keys)
        self.current=current

    @classmethod
    def from_env(cls):
        try:
            keys={int(v):base64.b64decode(k,validate=True) for v,k in json.loads(os.environ["GATEWAY_CREDENTIAL_KEYS"]).items()}
            return cls(keys,int(os.environ["GATEWAY_CREDENTIAL_CURRENT"]))
        except Exception:
            raise CredentialError("invalid key configuration") from None

    def encrypt(self,tenant,account,provider,plaintext):
        nonce=os.urandom(12)
        v=self.current
        return v,nonce,AESGCM(self._keys[v]).encrypt(nonce,plaintext,_aad(tenant,account,provider,v))

    def decrypt(self,tenant,account,provider,version,nonce,ciphertext):
        try:
            return AESGCM(self._keys[version]).decrypt(bytes(nonce),bytes(ciphertext),_aad(tenant,account,provider,version))
        except Exception:
            raise CredentialError("credential authentication failed") from None

def store(pool,user,tenant,account,provider,keyring,plaintext):
    with _authorized_transaction(pool,user,tenant,"credential.manage") as conn:
        v,n,c=keyring.encrypt(tenant,account,provider,plaintext)
        conn.execute("""INSERT INTO encrypted_credential VALUES (%s,%s,%s,%s,%s,%s)
          ON CONFLICT (tenant_id,account_id,provider) DO UPDATE SET key_version=EXCLUDED.key_version,nonce=EXCLUDED.nonce,ciphertext=EXCLUDED.ciphertext""",(tenant,account,provider,v,n,c))
        _append(conn,user,tenant,"credential.store",account)

def load(pool,user,tenant,account,provider,keyring):
    with _authorized_transaction(pool,user,tenant,"credential.read") as conn:
        row=conn.execute("SELECT key_version,nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s AND account_id=%s AND provider=%s",(tenant,account,provider)).fetchone()
        if not row:
            raise CredentialError("credential unavailable")
        plaintext=keyring.decrypt(tenant,account,provider,*row)
        _append(conn,user,tenant,"credential.read",account)
        return plaintext

def rotate(pool,user,tenant,account,provider,keyring):
    with _authorized_transaction(pool,user,tenant,"credential.manage") as conn:
        row=conn.execute("SELECT key_version,nonce,ciphertext FROM encrypted_credential WHERE tenant_id=%s AND account_id=%s AND provider=%s FOR UPDATE",(tenant,account,provider)).fetchone()
        if not row:
            raise CredentialError("credential unavailable")
        plaintext=keyring.decrypt(tenant,account,provider,*row)
        v,n,c=keyring.encrypt(tenant,account,provider,plaintext)
        conn.execute("UPDATE encrypted_credential SET key_version=%s,nonce=%s,ciphertext=%s WHERE tenant_id=%s AND account_id=%s AND provider=%s",(v,n,c,tenant,account,provider))
        _append(conn,user,tenant,"credential.rotate",account)
