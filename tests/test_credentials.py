import secrets
from uuid import uuid4
import pytest
from backend.credentials import Keyring,CredentialError

def test_roundtrip_nonce_and_rotation():
    t,a=uuid4(),uuid4()
    key=secrets.token_bytes(32)
    ring=Keyring({1:key},1)
    secret=secrets.token_bytes(32)
    first=ring.encrypt(t,a,"telegram",secret)
    second=ring.encrypt(t,a,"telegram",secret)
    assert first[1]!=second[1]
    assert ring.decrypt(t,a,"telegram",*first)==secret
    new=Keyring({1:key,2:secrets.token_bytes(32)},2)
    assert new.decrypt(t,a,"telegram",*first)==secret
    assert new.encrypt(t,a,"telegram",secret)[0]==2

@pytest.mark.parametrize("kind",["tenant","account","provider","key","tamper","nonce","version"])
def test_authentication_failure(kind):
    t,a=uuid4(),uuid4()
    ring=Keyring({1:secrets.token_bytes(32)},1)
    v,n,c=ring.encrypt(t,a,"telegram",b"test")
    p="telegram"
    if kind=="tenant": t=uuid4()
    if kind=="account": a=uuid4()
    if kind=="provider": p="max"
    if kind=="key": ring=Keyring({1:secrets.token_bytes(32)},1)
    if kind=="tamper": c=bytes([c[0]^1])+c[1:]
    if kind=="nonce": n=bytes([n[0]^1])+n[1:]
    if kind=="version": v=2
    with pytest.raises(CredentialError,match="authentication failed"):
        ring.decrypt(t,a,p,v,n,c)
