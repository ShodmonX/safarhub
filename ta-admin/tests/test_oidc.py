import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from authlib.jose import JsonWebKey, jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from safarhub_admin.oidc import OIDCError, discover, exchange_code, pkce_pair, validate_id_token, _request_json


@pytest.fixture
def fixture_token():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    key = JsonWebKey.import_key(pem, {"kid": "fixture-key", "use": "sig"})
    public = _public_jwk(private)
    now = int(time.time())
    claims = {
        "iss": "https://issuer.test", "sub": "fixture-subject", "aud": "admin-client",
        "iat": now, "exp": now + 300, "nonce": "expected-nonce", "acr": "urn:example:mfa",
        "auth_time": now,
    }
    token = jwt.encode({"alg": "RS256", "kid": "fixture-key"}, claims, key).decode()
    return token, {"keys": [public]}, claims


def test_oidc_accepts_signed_prebound_subject_with_recent_mfa(fixture_token):
    token, jwks, _ = fixture_token

    identity = validate_id_token(
        token, jwks, issuer="https://issuer.test", audience="admin-client",
        nonce="expected-nonce", accepted_acr={"urn:example:mfa"},
    )

    assert (identity["issuer"], identity["subject"]) == ("https://issuer.test", "fixture-subject")


@pytest.mark.parametrize("field,value", [
    ("iss", "https://wrong.test"), ("aud", "other-client"),
    ("nonce", "wrong-nonce"), ("acr", "urn:example:password"),
    ("auth_time", int(time.time()) - 900),
])
def test_oidc_rejects_wrong_issuer_audience_nonce_or_mfa(fixture_token, field, value):
    _token, jwks, claims = fixture_token
    claims[field] = value
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    signing_key = JsonWebKey.import_key(pem, {"kid": "fixture-key", "use": "sig"})
    token = jwt.encode({"alg": "RS256", "kid": "fixture-key"}, claims, signing_key).decode()
    jwks = {"keys": [_public_jwk(key)]}

    with pytest.raises(OIDCError):
        validate_id_token(
            token, jwks, issuer="https://issuer.test", audience="admin-client",
            nonce="expected-nonce", accepted_acr={"urn:example:mfa"},
        )


def test_oidc_rejects_signature_tampering(fixture_token):
    token, jwks, _ = fixture_token
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload}.{base64.urlsafe_b64encode(b'bad').rstrip(b'=').decode()}"

    with pytest.raises(OIDCError):
        validate_id_token(
            tampered, jwks, issuer="https://issuer.test", audience="admin-client",
            nonce="expected-nonce", accepted_acr={"urn:example:mfa"},
        )


@pytest.mark.parametrize("missing", ["exp", "iat"])
def test_oidc_requires_expiry_and_issue_time_claims(fixture_token, missing):
    _token, _jwks, claims = fixture_token
    claims.pop(missing)
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    signing_key = JsonWebKey.import_key(pem, {"kid": "fixture-key", "use": "sig"})
    token = jwt.encode({"alg": "RS256", "kid": "fixture-key"}, claims, signing_key).decode()

    with pytest.raises(OIDCError, match="expiry and issue time"):
        validate_id_token(
            token, {"keys": [_public_jwk(private)]}, issuer="https://issuer.test",
            audience="admin-client", nonce="expected-nonce", accepted_acr={"urn:example:mfa"},
        )


@pytest.mark.parametrize("missing", ["nonce", "acr", "auth_time"])
def test_oidc_requires_nonce_and_recent_mfa_claims(fixture_token, missing):
    _token, _jwks, claims = fixture_token
    claims.pop(missing)
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    signing_key = JsonWebKey.import_key(pem, {"kid": "fixture-key", "use": "sig"})
    token = jwt.encode({"alg": "RS256", "kid": "fixture-key"}, claims, signing_key).decode()

    with pytest.raises(OIDCError):
        validate_id_token(
            token, {"keys": [_public_jwk(private)]}, issuer="https://issuer.test",
            audience="admin-client", nonce="expected-nonce", accepted_acr={"urn:example:mfa"},
        )


def test_oidc_discovery_requires_https_and_exact_issuer(monkeypatch):
    import safarhub_admin.oidc as oidc

    with pytest.raises(OIDCError, match="HTTPS"):
        oidc.discover("http://issuer.test")
    monkeypatch.setattr(oidc, "_request_json", lambda *args, **kwargs: {"issuer": "https://other.test"})

    with pytest.raises(OIDCError, match="issuer mismatch"):
        oidc.discover("https://issuer.test")


def test_pkce_pairs_use_s256_and_unique_verifiers():
    first, first_challenge = pkce_pair()
    second, second_challenge = pkce_pair()

    assert first != second
    assert first_challenge != second_challenge
    assert len(first_challenge) == 43


def test_local_fake_provider_exercises_discovery_exchange_jwks_and_token_validation():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwks = {"keys": [_public_jwk(private)]}
    issuer_box = {}
    nonce = "local-provider-nonce"
    now = int(time.time())

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/.well-known/openid-configuration":
                base = issuer_box["issuer"]
                self.respond({
                    "issuer": base, "authorization_endpoint": base + "/authorize",
                    "token_endpoint": base + "/token", "jwks_uri": base + "/jwks",
                    "token_endpoint_auth_methods_supported": ["client_secret_post"],
                })
            elif self.path == "/jwks":
                self.respond(jwks)
            else:
                self.send_error(404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
            fields = parse_qs(body)
            assert fields["client_id"] == ["fixture-client"]
            assert fields["client_secret"] == ["synthetic-secret"]
            assert fields["code_verifier"] == ["fixture-verifier"]
            claims = {
                "iss": issuer_box["issuer"], "sub": "local-subject", "aud": "fixture-client",
                "iat": now, "exp": now + 300, "nonce": nonce,
                "acr": "urn:example:mfa", "auth_time": now,
            }
            key = JsonWebKey.import_key(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()), {"kid": "fixture-key", "use": "sig"})
            token = jwt.encode({"alg": "RS256", "kid": "fixture-key"}, claims, key).decode()
            self.respond({"id_token": token, "access_token": "synthetic"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    issuer_box["issuer"] = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        metadata = discover(issuer_box["issuer"], allow_http=True)
        tokens = exchange_code(
            metadata, code="synthetic-code", redirect_uri="https://admin.test/auth/oidc/callback",
            client_id="fixture-client", client_secret="synthetic-secret",
            verifier="fixture-verifier", allow_http=True,
        )
        received_jwks = _request_json(metadata["jwks_uri"], allow_http=True)
        identity = validate_id_token(
            tokens["id_token"], received_jwks, issuer=issuer_box["issuer"],
            audience="fixture-client", nonce=nonce, accepted_acr={"urn:example:mfa"},
        )
        assert identity["subject"] == "local-subject"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
def _public_jwk(private_key):
    numbers = private_key.public_key().public_numbers()
    encode = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode()
    return {
        "kty": "RSA", "kid": "fixture-key", "use": "sig", "alg": "RS256",
        "n": encode(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": encode(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }
