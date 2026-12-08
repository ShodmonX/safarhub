from base64 import b64decode, b64encode
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from nacl.public import PublicKey, SealedBox


def build_synthetic_event(source_id, subject_ref, message_id, text, at, environment):
    if environment not in {"dev", "test"}:
        raise ValueError("Synthetic events are limited to local environments")
    return build_source_event(source_id, subject_ref, message_id, text, at, environment, 1)


def build_source_event(source_id, subject_ref, message_id, text, at, environment,
                       authorization_revision, *, received_at=None, edit_revision=0):
    if environment not in {"dev", "test", "prod"}:
        raise ValueError("Unknown source environment")
    if at.tzinfo is None:
        raise ValueError("Source timestamps require a timezone")
    content = text.encode("utf-8")
    if not 0 < len(content) <= 16384:
        raise ValueError("Source content must be between 1 and 16384 bytes")
    key = PublicKey(b64decode(Path("/run/secrets/raw_public_key").read_text(), validate=True))
    ciphertext = b64encode(SealedBox(key).encrypt(content)).decode()
    event_id = str(uuid4())
    return {
        "event_id": event_id,
        "event_type": "source.message_observed.v1",
        "schema_version": 1,
        "producer": "ta-telegram-listener",
        "environment": environment,
        "occurred_at": at.isoformat(),
        "aggregate": {
            "type": "source_message",
            "id": str(uuid5(NAMESPACE_URL, f"safarhub:{source_id}:{message_id}")),
            "version": edit_revision + 1,
        },
        "correlation_id": event_id,
        "source_authorization_revision": authorization_revision,
        "payload": {
            "source_id": str(source_id),
            "subject_ref": str(subject_ref),
            "message_id": message_id,
            "edit_revision": edit_revision,
            "authored_at": at.isoformat(),
            "received_at": (received_at or at).isoformat(),
            "encrypted_content": ciphertext,
        },
    }
