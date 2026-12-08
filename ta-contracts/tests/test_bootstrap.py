from base64 import b64decode

from nacl.signing import SigningKey

from safarhub_infrastructure.secrets import bootstrap


def test_bootstrap_preserves_admin_signing_key_and_refreshes_matching_public_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAFARHUB_ENV", "test")

    bootstrap()
    secret_dir = tmp_path / ".secrets" / "test"
    private_path = secret_dir / "admin_signing_key"
    private_bytes = private_path.read_bytes()
    verify_key = SigningKey(b64decode(private_bytes, validate=True)).verify_key
    assert b64decode((secret_dir / "admin_public_key").read_bytes(), validate=True) == bytes(verify_key)

    bootstrap()

    assert private_path.read_bytes() == private_bytes
    assert b64decode((secret_dir / "admin_public_key").read_bytes(), validate=True) == bytes(verify_key)
