from __future__ import annotations

from collections import namedtuple
from dataclasses import dataclass
from datetime import datetime

from .grants import Grant

Session = namedtuple("Session", "session_id username csrf_token expires_at")


@dataclass(frozen=True)
class Operator:
    username: str
    scope: dict[str, bool]
    grants: tuple[Grant, ...] = ()
    version: int = 1
    issuer: str | None = None
    subject: str | None = None


def password_hash(password: str, salt: bytes | None = None) -> str:
    import base64
    import hashlib
    import secrets

    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return "pbkdf2_sha256$310000$%s$%s" % (
        base64.urlsafe_b64encode(salt).decode(),
        base64.urlsafe_b64encode(digest).decode(),
    )


def password_matches(password: str, encoded: str) -> bool:
    import base64
    import hashlib
    import hmac

    try:
        scheme, rounds, salt, expected = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.urlsafe_b64decode(salt), int(rounds),
        )
        return hmac.compare_digest(actual, base64.urlsafe_b64decode(expected))
    except (ValueError, TypeError):
        return False


def is_expired(session: Session, now: datetime) -> bool:
    expires_at = session.expires_at
    if isinstance(expires_at, (int, float)):
        return expires_at <= now.timestamp()
    return expires_at <= now
