from base64 import b64decode
from datetime import datetime, timezone
from hmac import digest
from pathlib import Path
from uuid import uuid4

from nacl.public import PrivateKey, SealedBox

from safarhub_contracts.delivery import enqueue
from safarhub_contracts.events import validate_event
from safarhub_contracts.admin_fence import lock_message, lock_subject

from .authorization import check


def persist_observation(connection, event, *, environment, at=None):
    event = validate_event(event, environment=environment)
    if event["event_type"] != "source.message_observed.v1":
        raise ValueError("Expected a source observation")
    at = at if at is not None else datetime.now(timezone.utc)
    payload = event["payload"]
    if type(payload["edit_revision"]) is not int or not 0 <= payload["edit_revision"] < 2**63:
        raise ValueError("Invalid Telegram edit revision")
    with connection.transaction():
        lock_subject(connection, environment, payload["source_id"], payload["subject_ref"])
        lock_message(connection, environment, payload["source_id"], payload["message_id"])
        authorization = check(
            connection, payload["subject_ref"], payload["source_id"], payload["message_id"],
            "COLLECT", at, environment, lock=True,
        )
        if not authorization.allowed or authorization.revision != event["source_authorization_revision"]:
            return None
        latest = connection.execute("""
            SELECT max(edit_revision) FROM message_versions
            WHERE source_id=%s AND message_id=%s
        """, (payload["source_id"], payload["message_id"])).fetchone()[0]
        if latest is not None and latest > payload["edit_revision"]:
            return None

        key = b64decode(Path("/run/secrets/raw_private_key").read_text(), validate=True)
        sealed = b64decode(payload["encrypted_content"], validate=True)
        plaintext = SealedBox(PrivateKey(key)).decrypt(sealed)
        if not 0 < len(plaintext) <= 16384:
            raise ValueError("Invalid plaintext content length")
        hash_key = digest(key, b"safarhub:raw-content:v1", "sha256")
        content_hash = digest(hash_key, plaintext, "sha256").hex()
        version_id = uuid4()
        source_key = (payload["source_id"], payload["message_id"], payload["edit_revision"])
        inserted = connection.execute("""
            INSERT INTO message_versions (
                id, source_id, message_id, edit_revision, subject_ref, authorization_revision, permission_ref,
                collection_epoch,authored_at, received_at, encrypted_content, content_hash
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_id, message_id, edit_revision) DO NOTHING RETURNING id
        """, (version_id, *source_key, payload["subject_ref"], authorization.revision, authorization.proof_ref,
              authorization.collection_epoch,payload["authored_at"], payload["received_at"], payload["encrypted_content"],
              content_hash)).fetchone()
        if not inserted:
            existing = connection.execute("""
                SELECT id FROM message_versions
                WHERE source_id = %s AND message_id = %s AND edit_revision = %s
                  AND subject_ref = %s AND content_hash = %s AND revoked_at IS NULL
            """, (*source_key, payload["subject_ref"], content_hash)).fetchone()
            return existing[0] if existing else None

        event_id = str(uuid4())
        enqueue(connection, {
            "event_id": event_id,
            "event_type": "raw.message_persisted.v1",
            "schema_version": 1,
            "producer": "ta-raw-ingest",
            "environment": environment,
            "occurred_at": at.isoformat(),
            "aggregate": {"type": "raw_message_version", "id": str(version_id), "version": 1},
            "correlation_id": event["correlation_id"],
            "causation_id": event["event_id"],
            "source_authorization_revision": authorization.revision,
            "payload": {"raw_version_id": str(version_id), "authorization_revision": authorization.revision,
                        "content_hash": content_hash},
        }, environment=environment)
        return version_id


def invalidate_observation(connection, source_id, subject_ref, message_id, edit_revision, *, environment, at=None):
    """Retire a previously accepted Telegram message using metadata only."""
    from .erasure import erase_source_evidence

    at = at if at is not None else datetime.now(timezone.utc)
    if (environment not in {"dev", "test", "prod"} or at.tzinfo is None
            or not isinstance(message_id, str) or not message_id
            or type(edit_revision) is not int or not 0 <= edit_revision < 2**63):
        raise ValueError("Invalid message invalidation scope")
    with connection.transaction():
        lock_subject(connection, environment, str(source_id), str(subject_ref))
        lock_message(connection, environment, str(source_id), message_id)
        authorization = check(connection, subject_ref, source_id, message_id, "COLLECT", at,
                              environment, lock=True)
        if not authorization.allowed:
            return False
        current = connection.execute("""
            SELECT max(edit_revision),bool_or(encrypted_content IS NOT NULL AND revoked_at IS NULL)
            FROM message_versions WHERE source_id=%s AND subject_ref=%s AND message_id=%s
        """, (source_id, subject_ref, message_id)).fetchone()
        if current[0] is None or edit_revision < current[0]:
            return False
        has_live_content = bool(current[1])
        if edit_revision == current[0] and not has_live_content:
            return False
        if has_live_content:
            erase_source_evidence(connection, source_id, subject_ref, authorization.revision,
                                  at, environment, message_id=message_id)
        if edit_revision > current[0]:
            connection.execute("""
                INSERT INTO message_versions(id,source_id,subject_ref,message_id,edit_revision,
                  authorization_revision,permission_ref,collection_epoch,authored_at,received_at,
                  encrypted_content,content_hash,revoked_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,NULL,%s)
            """, (uuid4(), source_id, subject_ref, message_id, edit_revision,
                  authorization.revision, authorization.proof_ref, authorization.collection_epoch,
                  at, at, at))
        return has_live_content or edit_revision > current[0]
