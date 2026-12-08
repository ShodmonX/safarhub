from __future__ import annotations

from uuid import uuid4

from safarhub_contracts.delivery import consume_in_transaction
from safarhub_contracts.events import validate_event


class ReplayInactiveEvidence(RuntimeError):
    """Raised by the strict replay handler when its current evidence gate closes."""


def execute_one(db_factory, evidence_request, handler, *, environment, actor_authorize):
    token = uuid4()
    with db_factory() as db:
        with db.transaction():
            row = db.execute("""SELECT job_id,event_id,actor,environment,reason,grant_snapshot FROM replay_jobs
                WHERE status='PENDING' OR (status='RUNNING' AND lease_until<now())
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1""").fetchone()
            if not row:
                return False
            job_id, event_id, actor, job_environment, reason, grant_snapshot = row
            db.execute("""UPDATE replay_jobs SET status='RUNNING',lease_token=%s,
                        lease_until=now()+interval '60 seconds' WHERE job_id=%s""", (token, job_id))
            envelope = db.execute("SELECT envelope FROM dead_letter_events WHERE event_id=%s", (event_id,)).fetchone()

    status, error_code = "FAILED", "REPLAY_FAILED"
    run_handler = False
    try:
        event = envelope[0]
        validate_event(event, environment=environment, consumer_compatible=True)
        evidence_id = event.get("payload", {}).get("raw_version_id")
        evidence = None
        if event["event_type"] == "raw.message_persisted.v1":
            evidence = evidence_request("/evidence", [evidence_id]).get("evidence")
        source_id = (evidence or {}).get("source_id") or (evidence or {}).get("scope")
        if job_environment != environment or not evidence or not source_id:
            status, error_code = "REJECTED", "EVIDENCE_INACTIVE"
        elif event["event_type"] != "raw.message_persisted.v1":
            status, error_code = "REJECTED", "EVENT_NOT_REPLAYABLE"
        elif not _authorized_now(actor_authorize, actor, job_environment, source_id):
            status, error_code = "REJECTED", "ACTOR_SCOPE_MISSING"
        else:
            run_handler = True
    except Exception:
        status, error_code = "FAILED", "REPLAY_FAILED"

    with db_factory() as db:
        with db.transaction():
            claimed = db.execute("""SELECT 1 FROM replay_jobs
                WHERE job_id=%s AND status='RUNNING' AND lease_token=%s AND lease_until>clock_timestamp()
                FOR UPDATE""", (job_id, token)).fetchone()
            if not claimed:
                return True
            if run_handler:
                try:
                    with db.transaction():
                        applied = consume_in_transaction(db, event, handler)
                except ReplayInactiveEvidence:
                    status, error_code = "REJECTED", "EVIDENCE_INACTIVE"
                except Exception:
                    status, error_code = "FAILED", "REPLAY_FAILED"
                else:
                    status, error_code = (("SUCCEEDED", None) if applied else ("NOOP", "ALREADY_APPLIED"))
            updated = db.execute("""UPDATE replay_jobs SET status=%s,error_code=%s,finished_at=clock_timestamp(),
                    lease_token=NULL,lease_until=NULL WHERE job_id=%s AND status='RUNNING' AND lease_token=%s""",
                                 (status, error_code, job_id, token))
            if updated.rowcount != 1:
                raise RuntimeError("replay lease ownership changed before final status was committed")
    return True


def _authorized_now(authorize, actor, environment, source_id):
    try:
        return authorize(actor, environment, source_id) is True
    except Exception:
        return False
