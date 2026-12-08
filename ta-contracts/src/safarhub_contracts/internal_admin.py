"""Short-lived signed request contexts for owner-service admin APIs."""
from __future__ import annotations

import base64
import hashlib
import json
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.error import HTTPError

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def issue_context(key: SigningKey, *, environment: str, audience: str, route: str,
                  principal: str, grants: list[dict], payload: dict, now: int | None = None) -> str:
    issued = int(time.time() if now is None else now)
    if (environment not in {"dev", "test", "prod"} or audience not in {"raw", "catalog", "booking", "release"}
            or not route.startswith("/admin/") or not principal or len(principal) > 120):
        raise ValueError("Invalid admin request context")
    claims = {
        "environment": environment, "audience": audience, "route": route,
        "principal": principal, "grants": grants,
        "payload_sha256": hashlib.sha256(_canonical(payload)).hexdigest(),
        "iat": issued, "exp": issued + 30,
    }
    body = _encode(_canonical(claims))
    signature = key.sign(body.encode("ascii")).signature
    return f"{body}.{_encode(signature)}"


def verify_context(token: str, key: VerifyKey | bytes, *, environment: str, audience: str,
                   route: str, payload: dict, now: int | None = None) -> dict:
    try:
        body, signature = token.split(".", 1)
        verify_key = key if isinstance(key, VerifyKey) else VerifyKey(key)
        verify_key.verify(body.encode("ascii"), _decode(signature))
        claims = json.loads(_decode(body))
        current = int(time.time() if now is None else now)
        if (claims["environment"] != environment or claims["audience"] != audience
                or claims["route"] != route or claims["iat"] > current + 2
                or claims["exp"] <= current or claims["exp"] - claims["iat"] > 30
                or not isinstance(claims["principal"], str)
                or not isinstance(claims["grants"], list)
                or claims["payload_sha256"] != hashlib.sha256(_canonical(payload)).hexdigest()):
            raise ValueError("Invalid admin request context")
        return claims
    except (BadSignatureError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("Invalid admin request context") from error


class AdminPostError(RuntimeError):
    def __init__(self, code, status, details=None):
        super().__init__(code)
        self.status = status
        self.details = details or {}


def post_admin(base: str, route: str, payload: dict, context: str) -> dict:
    request = Request(f"{base}{route}", data=_canonical(payload), method="POST", headers={
        "Content-Type": "application/json", "X-Admin-Context": context,
    })
    try:
        class RejectRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        with build_opener(RejectRedirect).open(request, timeout=3) as response:
            result = json.loads(response.read(512_000))
    except HTTPError as error:
        try:
            body = json.loads(error.read(4096))
            detail = body.get("error", "unavailable")
        except Exception:
            body = {}
            detail = "unavailable"
        raise AdminPostError(detail, error.code, body) from None
    except Exception as error:
        raise OSError("owner_unavailable") from error
    if not isinstance(result, dict):
        raise OSError("owner_unavailable")
    return result
