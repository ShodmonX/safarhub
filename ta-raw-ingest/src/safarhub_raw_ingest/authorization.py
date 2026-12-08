from dataclasses import dataclass
from psycopg.pq import TransactionStatus
from safarhub_contracts.admin_fence import lock_subject


@dataclass(frozen=True)
class AuthorizationDecision:
    allowed: bool
    revision: int | None = None
    proof_ref: str | None = None
    collection_epoch: object | None = None


def check(connection, subject_ref, source_id, message_ref, purpose, at, environment, *,
          lock=False, proof_ref=None):
    if environment not in {"dev", "test", "prod"} or at.tzinfo is None or not message_ref:
        return AuthorizationDecision(False)
    statement = """
        SELECT revision, proof_ref,
          CASE WHEN collection_epoch='-infinity' THEN '1900-01-01T00:00:00Z'::timestamptz
               ELSE collection_epoch END
        FROM source_authorizations
        WHERE source_id = %s AND subject_ref = %s AND environment = %s
          AND revoked_at IS NULL AND effective_at <= %s
          AND (expires_at IS NULL OR %s < expires_at) AND %s = ANY (purposes)
          AND (%s::text IS NULL OR proof_ref = %s)
    """
    if lock:
        statement += " FOR UPDATE"
    row = connection.execute(statement, (source_id, subject_ref, environment, at, at, purpose,
                                         proof_ref, proof_ref)).fetchone()
    return AuthorizationDecision(True, row[0], row[1], row[2]) if row else AuthorizationDecision(False)


def register_fixture_source(connection, source_id, subject_ref, environment):
    if environment not in {"dev", "test"}:
        raise ValueError("Synthetic permissions are limited to local environments")
    row = connection.execute("""
        INSERT INTO source_authorizations (
            source_id, subject_ref, environment, revision, effective_at, collection_epoch,purposes, proof_ref
        )
        VALUES (%s, %s, %s, 1, '-infinity', '1900-01-01T00:00:00Z', ARRAY['COLLECT', 'PUBLISH'], 'synthetic-fixture')
        ON CONFLICT (source_id, subject_ref, environment) DO NOTHING
        RETURNING revision
    """, (source_id, subject_ref, environment)).fetchone()
    return row[0] if row else None


def revoke(connection, source_id, subject_ref, *, at, environment):
    from .erasure import erase_source_evidence

    if environment not in {"dev", "test", "prod"} or at.tzinfo is None:
        raise ValueError("Invalid revocation scope")
    with connection.transaction():
        lock_subject(connection, environment, str(source_id), str(subject_ref))
        row = connection.execute("""
            UPDATE source_authorizations
            SET revoked_at = %s, revision = revision + 1
            WHERE source_id = %s AND subject_ref = %s AND environment = %s
              AND revoked_at IS NULL
            RETURNING revision
        """, (at, source_id, subject_ref, environment)).fetchone()
        if row:
            erase_source_evidence(connection, source_id, subject_ref, row[0], at, environment)


def revoke_ai_permission(connection, source_id, subject_ref, *, at, environment):
    if environment not in {"dev", "test", "prod"} or at.tzinfo is None:
        raise ValueError("Invalid revocation scope")
    with connection.transaction():
        lock_subject(connection, environment, str(source_id), str(subject_ref))
        row = connection.execute("""
            UPDATE source_authorizations
            SET purposes=array_remove(purposes,'AI_PROCESS'), ai_proof_ref=NULL, revision=revision+1
            WHERE source_id=%s AND subject_ref=%s AND environment=%s
              AND revoked_at IS NULL AND 'AI_PROCESS'=ANY(purposes)
            RETURNING revision
        """, (source_id, subject_ref, environment)).fetchone()
    return row[0] if row else None


def retire_expired_authorization(connection, source_id, subject_ref, *, expected_revision, at, environment):
    from .erasure import erase_source_evidence

    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='2s'")
        lock_subject(connection, environment, str(source_id), str(subject_ref))
        current = connection.execute("""
            SELECT revision,expires_at,revoked_at FROM source_authorizations
            WHERE source_id=%s AND subject_ref=%s AND environment=%s FOR UPDATE
        """, (source_id, subject_ref, environment)).fetchone()
        if (not current or current[0] != expected_revision or current[2] is not None
                or current[1] is None or current[1] > at):
            return None
        updated = connection.execute("""
            UPDATE source_authorizations SET revoked_at=%s,revision=revision+1
            WHERE source_id=%s AND subject_ref=%s AND environment=%s AND revision=%s
              AND revoked_at IS NULL AND expires_at<=%s RETURNING revision
        """, (at, source_id, subject_ref, environment, expected_revision, at)).fetchone()
        if updated:
            erase_source_evidence(connection, source_id, subject_ref, updated[0], at, environment)
            return updated[0]
    return None


def reconcile_expired(connection, *, at, environment, limit=500):
    if limit <= 0:
        return 0
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("expiry reconciliation requires an idle connection")
    swept, scanned = 0, 0
    scan_limit = limit * 4
    while swept < limit and scanned < scan_limit:
        with connection.transaction():
            expired = connection.execute("""
                SELECT source_id,subject_ref,revision FROM source_authorizations
                WHERE environment=%s AND revoked_at IS NULL AND expires_at<=%s
                ORDER BY expires_at,source_id,subject_ref LIMIT %s
            """, (environment, at, min(100, scan_limit - scanned))).fetchall()
        if not expired:
            break
        scanned += len(expired)
        for source_id, subject_ref, expected_revision in expired:
            if retire_expired_authorization(connection, source_id, subject_ref, expected_revision=expected_revision,
                                            at=at, environment=environment) is not None:
                swept += 1
                if swept >= limit:
                    break
    return swept
