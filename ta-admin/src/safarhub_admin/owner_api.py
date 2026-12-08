from __future__ import annotations

import base64
import os
from pathlib import Path

from nacl.signing import SigningKey
from safarhub_contracts.internal_admin import AdminPostError, issue_context, post_admin


OWNER_ROUTES = {
    "reviews": ("catalog", "/admin/reviews"),
    "catalog": ("catalog", "/admin/catalog"),
    "routes": ("catalog", "/admin/routes"),
    "sources": ("raw", "/admin/sources"),
    "import-preview": ("raw", "/admin/import/preview"),
    "import-apply": ("raw", "/admin/import/apply"),
    "revoke": ("raw", "/admin/revoke"),
    "parsing": ("catalog", "/admin/parsing"),
    "operations": ("catalog", "/admin/operations"),
    "catalog-audit": ("catalog", "/admin/operations"),
    "raw-operations": ("raw", "/admin/operations"),
    "raw-audit": ("raw", "/admin/operations"),
    "booking": ("booking", "/admin/booking"),
    "booking-audit": ("booking", "/admin/booking"),
    "release-status": ("release", "/admin/status"),
}


class OwnerServiceError(RuntimeError):
    def __init__(self, code, status, details=None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.details = details or {}


def request_owner(config, *, operation: str, payload: dict, principal, environment: str) -> dict:
    owner, route = OWNER_ROUTES[operation]
    test_call = config.get("owner_call") if config.get("testing") else None
    if test_call:
        return test_call(owner, route, payload, principal)
    env_name = {"raw": "RAW_ADMIN_URL", "catalog": "CATALOG_ADMIN_URL",
                "booking": "BOOKING_ADMIN_URL", "release": "RELEASE_ADMIN_URL"}[owner]
    base = config.get(f"{owner}_admin_url", os.environ.get(
        env_name,
        {"raw": "http://raw-api:8080", "catalog": "http://catalog-api:8080",
         "booking": "http://booking-api:8080", "release": "http://release-control:8080"}[owner],
    ))
    secret_dir = Path(os.environ.get("SAFARHUB_SECRET_DIR", "/run/secrets"))
    private_key = SigningKey(base64.b64decode((secret_dir / "admin_signing_key").read_text().strip(), validate=True))
    context = issue_context(
        private_key, environment=environment, audience=owner, route=route,
        principal=principal.username,
        grants=[grant.__dict__ for grant in principal.grants], payload=payload,
    )
    try:
        return post_admin(base, route, payload, context)
    except AdminPostError as error:
        raise OwnerServiceError(error.args[0], error.status, error.details) from None
