from __future__ import annotations

import base64
import hashlib
import json
import secrets
import ssl
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from authlib.jose import JsonWebKey, jwt


class OIDCError(ValueError):
    pass


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _request_json(url: str, *, data: bytes | None = None, timeout: float = 5, allow_http: bool = False):
    parsed = __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(url)
    if not url.startswith("https://") and not (allow_http and _loopback_http(parsed)):
        raise OIDCError("OIDC endpoints must use HTTPS")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=data, headers=headers)

    class TLSRedirectHandler(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            raise OIDCError("OIDC redirects are not allowed")

    try:
        opener = build_opener(TLSRedirectHandler, HTTPSHandler(context=ssl.create_default_context()))
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise OIDCError("OIDC endpoint failed")
            return json.loads(response.read(1_000_001))
    except (OSError, URLError, TimeoutError, json.JSONDecodeError) as error:
        raise OIDCError("OIDC endpoint unavailable") from error


def discover(issuer: str, *, allow_http: bool = False) -> dict:
    if not issuer:
        raise OIDCError("invalid configured issuer")
    parsed_issuer = __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(issuer)
    if parsed_issuer.scheme != "https" and not (allow_http and _loopback_http(parsed_issuer)):
        raise OIDCError("OIDC issuer must use HTTPS")
    metadata = _request_json(f"{issuer.rstrip('/')}/.well-known/openid-configuration", allow_http=allow_http)
    if metadata.get("issuer") != issuer:
        raise OIDCError("issuer mismatch")
    for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        endpoint = metadata.get(name)
        parsed = __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(endpoint) if isinstance(endpoint, str) else None
        if not isinstance(endpoint, str) or not endpoint.startswith("https://") and not (allow_http and _loopback_http(parsed)):
            raise OIDCError("OIDC endpoint must use HTTPS")
    methods = metadata.get("token_endpoint_auth_methods_supported", [])
    if "client_secret_post" not in methods:
        raise OIDCError("provider must support client_secret_post")
    return metadata


def _loopback_http(parsed) -> bool:
    import ipaddress
    if parsed is None or parsed.scheme != "http" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_id_token(token: str, jwks: dict, *, issuer: str, audience: str, nonce: str,
                      accepted_acr: set[str], now: int | None = None, max_auth_age: int = 300) -> dict:
    if not token or not isinstance(jwks, dict) or not jwks.get("keys"):
        raise OIDCError("missing signed identity evidence")
    try:
        first = token.split(".", 1)[0]
        header = json.loads(base64.urlsafe_b64decode(first + "=" * (-len(first) % 4)))
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise OIDCError("unsupported token signature")
        key_set = JsonWebKey.import_key_set(jwks)
        claims = jwt.decode(token, key_set)
        claims.validate(leeway=60)
    except OIDCError:
        raise
    except Exception as error:
        raise OIDCError("invalid identity token") from error
    current = int(time.time()) if now is None else now
    aud = claims.get("aud")
    if any(type(claims.get(name)) not in (int, float) for name in ("exp", "iat")):
        raise OIDCError("expiry and issue time are required")
    if claims["iat"] > current + 60 or claims["exp"] <= current - 60:
        raise OIDCError("identity token is outside its valid time window")
    if claims.get("iss") != issuer or not (aud == audience or isinstance(aud, list) and audience in aud):
        raise OIDCError("issuer or audience mismatch")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != audience:
        raise OIDCError("authorized party mismatch")
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise OIDCError("nonce mismatch")
    acr = claims.get("acr")
    auth_time = claims.get("auth_time")
    if not accepted_acr or acr not in accepted_acr or type(auth_time) is not int:
        raise OIDCError("required MFA evidence is missing")
    if auth_time > current + 60 or current - auth_time > max_auth_age:
        raise OIDCError("MFA evidence is not recent")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject or len(subject) > 255:
        raise OIDCError("invalid subject")
    return {"issuer": issuer, "subject": subject, "claims": claims}


def exchange_code(metadata: dict, *, code: str, redirect_uri: str, client_id: str,
                  client_secret: str, verifier: str, allow_http: bool = False) -> dict:
    form = urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "client_id": client_id, "client_secret": client_secret, "code_verifier": verifier,
    }).encode()
    return _request_json(metadata["token_endpoint"], data=form, allow_http=allow_http)
