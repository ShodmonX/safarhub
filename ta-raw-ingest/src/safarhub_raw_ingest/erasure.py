from uuid import uuid4

from safarhub_contracts.delivery import enqueue


def erase_source_evidence(connection, source_id, subject_ref, revision, at, environment, *, only=None,
                          message_id=None):
    erased = connection.execute("""
        UPDATE message_versions
        SET revoked_at = %s, encrypted_content = NULL, content_hash = NULL
        WHERE source_id = %s AND subject_ref = %s AND revoked_at IS NULL
          AND (%s::uuid IS NULL OR id = %s::uuid)
          AND (%s::text IS NULL OR message_id = %s::text)
        RETURNING id
    """, (at, source_id, subject_ref, only, only, message_id, message_id)).fetchall()
    correlation_id = str(uuid4())
    for (raw_version_id,) in erased:
        connection.execute("INSERT INTO erasure_log VALUES (%s, %s)", (raw_version_id, at))
        # Publish revocation even if an older persisted event was already in flight.
        enqueue(connection, {
            "event_id": str(uuid4()),
            "event_type": "raw.message_revoked.v1",
            "schema_version": 1,
            "producer": "ta-raw-ingest",
            "environment": environment,
            "occurred_at": at.isoformat(),
            "aggregate": {"type": "raw_message_version", "id": str(raw_version_id), "version": 2},
            "correlation_id": correlation_id,
            "source_authorization_revision": revision,
            "payload": {"raw_version_id": str(raw_version_id),
                        "reason": "SUBMISSION_CANCELLED" if only else "SOURCE_CONSENT_WITHDRAWN"},
        }, environment=environment)
    return len(erased)
