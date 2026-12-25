import subprocess
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from scripts import restore_drill as drill

def test_missing_backup_key(monkeypatch):
    monkeypatch.delenv("BACKUP_KEY_HEX",raising=False)
    with pytest.raises(RuntimeError,match="valid backup key required"):drill.backup_key()

@pytest.mark.parametrize("mode",["wrong-key","corrupt","truncated"])
def test_restore_authentication_failure(monkeypatch,tmp_path,mode):
    key=b"k"*32
    nonce=b"n"*12
    archive=nonce+AESGCM(key).encrypt(nonce,b"synthetic",b"gateway-backup-v1")
    if mode=="wrong-key":key=b"x"*32
    if mode=="corrupt":archive=archive[:-1]+bytes([archive[-1]^1])
    if mode=="truncated":archive=archive[:15]
    def forbidden(*args,**kwargs):pytest.fail("restore must not execute")
    monkeypatch.setattr(subprocess,"run",forbidden)
    path=tmp_path/"plain.dump"
    with pytest.raises(InvalidTag):drill.restore_archive(archive,key,"unused",path)
    assert not path.exists()

def test_restore_failure_cleanup(monkeypatch,tmp_path):
    key=b"k"*32
    nonce=b"n"*12
    archive=nonce+AESGCM(key).encrypt(nonce,b"synthetic",b"gateway-backup-v1")
    path=tmp_path/"plain.dump"
    def fail(args,**kwargs):
        assert "--single-transaction" in args
        assert path.read_bytes()==b"synthetic"
        raise subprocess.CalledProcessError(1,args)
    monkeypatch.setattr(subprocess,"run",fail)
    with pytest.raises(RuntimeError,match="restore failed"):drill.restore_archive(archive,key,"unused",path)
    assert not path.exists()
