from __future__ import annotations

import base64
import os
from pathlib import Path

from nacl.signing import VerifyKey

from safarhub_contracts.internal_admin import verify_context
from safarhub_contracts.internal_http import ServiceError

from .models import BookingError
from .store import BookingStore


def _authorized(path, payload, header):
    try:
        key = base64.b64decode(Path(os.environ.get("SAFARHUB_SECRET_DIR", "/run/secrets"),
                                    "admin_public_key").read_text().strip(), validate=True)
        claims = verify_context(header, VerifyKey(key), environment=os.environ["SAFARHUB_ENV"],
                                audience="booking", route=path, payload=payload)
    except Exception:
        raise ServiceError(403, "scope") from None
    if payload.get("action") == "audit":
        allowed = _has_audit_scope(claims)
    else:
        allowed = any(grant.get("role") == "BOOKING_SUPPORT"
                      and grant.get("environment") == claims["environment"]
                      and (grant.get("scope_type") == "global" or
                           (grant.get("scope_type") == "service" and grant.get("scope_id") == "booking"))
                      for grant in claims["grants"])
    if not allowed:
        raise ServiceError(403, "scope")
    return claims


def _has_audit_scope(claims):
    return any(grant.get("role") == "AUDITOR"
               and grant.get("environment") == claims["environment"]
               and (grant.get("scope_type") == "global" or
                    (grant.get("scope_type") == "service" and grant.get("scope_id") == "booking"))
               for grant in claims["grants"])


def _jsonable(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return str(value) if value.__class__.__name__ == "UUID" else value


def dispatch(path, payload, header, store=None):
    claims = _authorized(path, payload, header)
    if payload.get("action") == "review_driver" and not any(
        grant.get("role") == "BOOKING_SUPPORT" and grant.get("environment") == claims["environment"]
        and grant.get("scope_type") == "service" and grant.get("scope_id") == "booking.driver_review"
        for grant in claims["grants"]
    ):
        raise ServiceError(403, "scope")
    owner = store or BookingStore(__import__("safarhub_booking.__main__", fromlist=["configured_dsn"]).configured_dsn())
    if path != "/admin/booking":
        raise ServiceError(400, "invalid")
    if payload.get("action") == "audit":
        try:
            limit = int(payload.get("limit", 200))
            return {"actions": owner.admin_audit_snapshot(limit=limit)}
        except (TypeError, ValueError, BookingError):
            raise ServiceError(400, "invalid") from None
    if payload.get("action") == "dispute":
        try:
            import uuid
            expected = int(payload["expected_version"])
            if payload.get("if_match") != f'"{expected}"':
                raise ServiceError(412, "stale_version")
            dispute = owner.admin_open_dispute(
                uuid.UUID(payload["reservation_id"]), actor=claims["principal"],
                expected_version=expected, reason=payload["reason_code"],
                idempotency_key=payload["idempotency_key"],
            )
        except BookingError as error:
            status = 412 if error.code == "stale_version" else 409
            raise ServiceError(status, error.code) from None
        except ServiceError:
            raise
        except (KeyError, TypeError, ValueError):
            raise ServiceError(400, "invalid") from None
        return {"dispute_id": str(dispute.dispute_id), "reservation_id": str(dispute.reservation_id),
                "reason": dispute.reason, "opened_at": dispute.opened_at.isoformat()}
    if payload.get("action") == "review_driver":
        try:
            import uuid
            expected = int(payload["expected_revision"])
            if payload.get("if_match") != f'"{expected}"':
                raise ServiceError(412, "stale_version")
            return owner.admin_review_driver_challenge(
                uuid.UUID(payload["challenge_id"]), actor=claims["principal"],
                expected_revision=expected, reason_code=payload["reason_code"],
                decision=payload["decision"],
            )
        except ServiceError:
            raise
        except BookingError as error:
            status = 412 if error.code == "stale_version" else 409
            raise ServiceError(status, error.code) from None
        except (KeyError, TypeError, ValueError):
            raise ServiceError(400, "invalid") from None
    try:
        limit = int(payload.get("limit", 100))
        reservation_id = payload.get("reservation_id")
        if reservation_id:
            import uuid
            reservation_id = uuid.UUID(reservation_id)
        snapshot = owner.admin_snapshot(limit=limit, reservation_id=reservation_id)
    except (TypeError, ValueError):
        raise ServiceError(400, "invalid") from None
    return {"trips": _jsonable(snapshot["trips"]), "requests": _jsonable(snapshot["requests"]),
            "bookings": _jsonable(snapshot["bookings"]),
            "driver_challenges": _jsonable(snapshot["driver_challenges"]),
            "admin_actions": _jsonable(snapshot["admin_actions"])}
