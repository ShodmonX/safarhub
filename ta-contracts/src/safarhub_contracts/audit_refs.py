"""Stable, non-reversible actor references for audit projections and storage."""

from hashlib import sha256
import re


def opaque_actor_ref(service: str, actor: str) -> str:
    if service not in {"booking", "catalog", "raw"} or not isinstance(actor, str) or not actor:
        raise ValueError("invalid audit actor")
    prefix = f"{service}:actor:v1:"
    if re.fullmatch(re.escape(prefix) + r"[0-9a-f]{64}", actor):
        return actor
    digest = sha256(f"safarhub/audit/{service}/v1\0{actor}".encode("utf-8")).hexdigest()
    return prefix + digest
