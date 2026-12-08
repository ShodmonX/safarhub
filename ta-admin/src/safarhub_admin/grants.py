from __future__ import annotations

from dataclasses import dataclass

ROLE_NAMES = frozenset({
    "SOURCE_ADMIN", "ROUTE_EDITOR", "REVIEWER", "BOOKING_SUPPORT",
    "OPS", "RELEASE_APPROVER", "AUDITOR", "ACCESS_ADMIN",
})
SCOPE_TYPES = frozenset({"global", "source", "route", "service"})
ENVIRONMENTS = frozenset({"dev", "test", "prod"})


@dataclass(frozen=True)
class Grant:
    role: str
    environment: str
    scope_type: str
    scope_id: str

    def __post_init__(self):
        if self.environment not in ENVIRONMENTS:
            raise ValueError("unknown environment")
        if self.role not in ROLE_NAMES:
            raise ValueError("unknown role")
        if self.scope_type not in SCOPE_TYPES:
            raise ValueError("unknown scope type")
        if self.scope_type == "global" and self.scope_id != "*":
            raise ValueError("global scope must use '*'")
        if self.scope_type != "global" and (not self.scope_id or self.scope_id == "*"):
            raise ValueError("owner scope requires an id")


def has_grant(grants, role: str, environment: str, scope_type: str, scope_id: str) -> bool:
    return any(
        grant.role == role and grant.environment == environment
        and (grant.scope_type == "global" or (
            grant.scope_type == scope_type and grant.scope_id == scope_id
        ))
        for grant in grants
    )


def can_assign(grants, environment: str, subject: str, actor: str, requested: Grant) -> bool:
    if subject == actor or requested.environment != environment:
        return False
    return has_grant(
        grants, "ACCESS_ADMIN", environment, requested.scope_type, requested.scope_id,
    )
