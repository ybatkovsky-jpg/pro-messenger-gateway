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


@pytest.mark.parametrize("value", ["", "not-hex", "ab"*31, "ab"*33])
def test_invalid_backup_key_lengths_and_encoding(monkeypatch, value):
    monkeypatch.setenv("BACKUP_KEY_HEX", value)
    with pytest.raises(RuntimeError, match="valid backup key required"):
        drill.backup_key()


def test_backup_key_recovery_from_environment(monkeypatch):
    key = bytes(range(32))
    monkeypatch.setenv("BACKUP_KEY_HEX", key.hex())
    assert drill.backup_key() == key


def test_restore_success_cleanup(monkeypatch, tmp_path):
    key = bytes(range(32))
    nonce = b"n"*12
    archive = nonce + AESGCM(key).encrypt(
        nonce, b"synthetic", b"gateway-backup-v1"
    )
    path = tmp_path / "plain.dump"
    calls = []

    def restore(args, **kwargs):
        calls.append(args)
        assert args == [
            "pg_restore", "--exit-on-error", "--single-transaction",
            "-d", "unused", str(path),
        ]
        assert kwargs["check"] is True
        assert path.read_bytes() == b"synthetic"

    monkeypatch.setattr(subprocess, "run", restore)
    drill.restore_archive(archive, key, "unused", path)
    assert len(calls) == 1
    assert not path.exists()


@pytest.mark.parametrize("value", ["", "zz", "ab" * 31, "ab" * 33])
def test_invalid_credential_key(monkeypatch, value):
    monkeypatch.setenv("CREDENTIAL_KEY_HEX", value)
    with pytest.raises(RuntimeError, match="valid credential key required"):
        drill.credential_key()


def test_credential_key_external_recovery(monkeypatch):
    key = bytes(range(32))
    monkeypatch.setenv("CREDENTIAL_KEY_HEX", key.hex())
    assert drill.credential_key() == key


def test_credential_key_default_random(monkeypatch):
    monkeypatch.delenv("CREDENTIAL_KEY_HEX", raising=False)
    first, second = drill.credential_key(), drill.credential_key()
    assert len(first) == 32 and first != second
