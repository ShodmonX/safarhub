from base64 import b64decode
from pathlib import Path

from nacl.signing import SigningKey, VerifyKey

from safarhub_infrastructure.secrets import bootstrap


def test_bootstrap_creates_stable_distinct_admin_signing_pair(tmp_path, monkeypatch):
    monkeypatch.setenv("SAFARHUB_ENV", "test")
    monkeypatch.chdir(tmp_path)
    bootstrap()
    directory = Path(".secrets/test")
    private = b64decode((directory / "admin_signing_key").read_text(), validate=True)
    public = b64decode((directory / "admin_public_key").read_text(), validate=True)
    assert bytes(SigningKey(private).verify_key) == public
    assert len(VerifyKey(public).encode()) == 32
    bootstrap()
    assert b64decode((directory / "admin_signing_key").read_text(), validate=True) == private
