from datetime import UTC, datetime
from os import environ
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from safarhub_catalog.replay import execute_one


def connect():
    return psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                           password=Path("/run/secrets/catalog_app").read_text().strip())


def clean_pending():
    with connect() as db:
        db.execute("""UPDATE replay_jobs SET status='FAILED',error_code='TEST_RESET',finished_at=now(),
            lease_token=NULL,lease_until=NULL WHERE status IN ('PENDING','RUNNING')""")


def cleanup_replay(event_id, evidence_id, job_id):
    with connect() as db:
        db.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))


def terminal_event(event_id, evidence_id):
    now = datetime.now(UTC).isoformat()
    return {"event_id": str(event_id), "event_type": "raw.message_persisted.v1", "schema_version": 1,
            "occurred_at": now, "producer": "ta-raw-ingest", "environment": environ["SAFARHUB_ENV"],
            "aggregate": {"type": "MessageVersion", "id": str(evidence_id), "version": 1},
            "correlation_id": str(uuid4()), "causation_id": None,
            "source_authorization_revision": 1,
            "payload": {"raw_version_id": str(evidence_id), "authorization_revision": 1,
                        "content_hash": "a" * 64}}


def test_selected_replay_reuses_event_id_and_inbox_dedup_prevents_second_effect():
    clean_pending()
    event_id, evidence_id = uuid4(), uuid4()
    event = terminal_event(event_id, evidence_id)
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5) ON CONFLICT DO NOTHING",
                   (event_id, Jsonb(event)))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,grant_snapshot,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'replay selected event',%s,'PENDING')",
                   (uuid4(), event_id, environ["SAFARHUB_ENV"], Jsonb([
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "service", "scope_id": "catalog"},
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "source", "scope_id": "source-1"},
                   ])))

    def current_evidence(path, ids):
        assert path == "/evidence" and ids == [str(evidence_id)]
        return {"evidence": {"id": str(evidence_id), "scope": "source-1", "ai_allowed": False}}

    assert execute_one(connect, current_evidence, lambda _db, _event: None,
                       environment=environ["SAFARHUB_ENV"],
                       actor_authorize=lambda actor, env, source: actor == "test-operator" and env == environ["SAFARHUB_ENV"] and source == "source-1")
    with connect() as db:
        assert db.execute("SELECT status,error_code FROM replay_jobs WHERE event_id=%s ORDER BY created_at DESC LIMIT 1",
                          (event_id,)).fetchone() == ("SUCCEEDED", None)
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 1
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,grant_snapshot,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'duplicate replay',%s,'PENDING')",
                   (uuid4(), event_id, environ["SAFARHUB_ENV"], Jsonb([
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "service", "scope_id": "catalog"},
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "source", "scope_id": "source-1"},
                   ])))
    assert execute_one(connect, current_evidence, lambda _db, _event: None,
                       environment=environ["SAFARHUB_ENV"],
                       actor_authorize=lambda *_: True)
    with connect() as db:
        assert db.execute("SELECT status,error_code FROM replay_jobs WHERE event_id=%s ORDER BY created_at DESC LIMIT 1",
                          (event_id,)).fetchone() == ("NOOP", "ALREADY_APPLIED")
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 1
        db.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))
        db.execute("DELETE FROM inbox_events WHERE event_id=%s", (event_id,))


def test_replay_rejects_inactive_or_revoked_evidence_before_consume():
    clean_pending()
    event_id, evidence_id = uuid4(), uuid4()
    event = terminal_event(event_id, evidence_id)
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,grant_snapshot,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'replay selected event',%s,'PENDING')",
                   (uuid4(), event_id, environ["SAFARHUB_ENV"], Jsonb([
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "service", "scope_id": "catalog"},
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "source", "scope_id": "source-1"},
                   ])))
    effects = []
    assert execute_one(connect, lambda *_: {"evidence": None},
                       lambda _db, _event: effects.append(True), environment=environ["SAFARHUB_ENV"],
                       actor_authorize=lambda *_: True)
    with connect() as db:
        assert db.execute("SELECT status,error_code FROM replay_jobs WHERE event_id=%s",
                          (event_id,)).fetchone() == ("REJECTED", "EVIDENCE_INACTIVE")
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 0
        db.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))
    assert effects == []


def test_replay_rechecks_current_actor_scope_after_enqueue_before_consume():
    clean_pending()
    event_id, evidence_id = uuid4(), uuid4()
    event = terminal_event(event_id, evidence_id)
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,grant_snapshot,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'replay selected event',%s,'PENDING')",
                   (uuid4(), event_id, environ["SAFARHUB_ENV"], Jsonb([
                       {"role": "OPS", "environment": environ["SAFARHUB_ENV"], "scope_type": "global", "scope_id": "*"},
                   ])))
    effects = []
    result = execute_one(
        connect,
        lambda *_: {"evidence": {"id": str(evidence_id), "scope": "source-1", "ai_allowed": False}},
        lambda _db, _event: effects.append(True),
        environment=environ["SAFARHUB_ENV"],
        actor_authorize=lambda actor, env, source: False,  # membership was revoked after enqueue
    )
    assert result is True
    with connect() as db:
        assert db.execute("SELECT status,error_code FROM replay_jobs WHERE event_id=%s",
                          (event_id,)).fetchone() == ("REJECTED", "ACTOR_SCOPE_MISSING")
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 0
        db.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))
    assert effects == []


def test_replay_authorizer_outage_fails_closed_without_consuming_original_event():
    clean_pending()
    event_id, evidence_id = uuid4(), uuid4()
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)",
                   (event_id, Jsonb(terminal_event(event_id, evidence_id))))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,grant_snapshot,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'replay selected event',%s,'PENDING')",
                   (uuid4(), event_id, environ["SAFARHUB_ENV"], Jsonb([])))
    effects = []
    def unavailable(*_args):
        raise OSError("identity service unavailable")
    assert execute_one(connect,
                       lambda *_: {"evidence": {"id": str(evidence_id), "scope": "source-1"}},
                       lambda _db, _event: effects.append(True),
                       environment=environ["SAFARHUB_ENV"], actor_authorize=unavailable)
    with connect() as db:
        assert db.execute("SELECT status,error_code FROM replay_jobs WHERE event_id=%s", (event_id,)).fetchone() == (
            "REJECTED", "ACTOR_SCOPE_MISSING")
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 0
        db.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))
    assert effects == []


def test_replay_status_failure_rolls_back_inbox_and_handler_effects():
    clean_pending()
    event_id, evidence_id, job_id = uuid4(), uuid4(), uuid4()
    event = terminal_event(event_id, evidence_id)
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'rollback test','PENDING')",
                   (job_id, event_id, environ["SAFARHUB_ENV"]))
    class FailFinalStatus:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def transaction(self):
            return self.connection.transaction()

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, params=()):
            if "UPDATE replay_jobs SET status=%s,error_code=%s" in query:
                raise RuntimeError("forced replay completion failure")
            return self.connection.execute(query, params)

    def fail_final_status_connect():
        return FailFinalStatus(connect())

    def handler(db, _event):
        db.execute("INSERT INTO withdrawals(evidence_id) VALUES (%s)", (evidence_id,))

    try:
        with pytest.raises(RuntimeError, match="forced replay completion failure"):
            execute_one(fail_final_status_connect,
                        lambda *_: {"evidence": {"id": str(evidence_id), "scope": "source-1"}},
                        handler, environment=environ["SAFARHUB_ENV"], actor_authorize=lambda *_: True)
        with connect() as db:
            assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM withdrawals WHERE evidence_id=%s", (evidence_id,)).fetchone()[0] == 0
            assert db.execute("SELECT status FROM replay_jobs WHERE job_id=%s", (job_id,)).fetchone()[0] == "RUNNING"
    finally:
        cleanup_replay(event_id, evidence_id, job_id)


def test_replay_with_lost_lease_token_does_not_run_handler_or_write_status():
    clean_pending()
    event_id, evidence_id, job_id, replacement_token = uuid4(), uuid4(), uuid4(), uuid4()
    event = terminal_event(event_id, evidence_id)
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'lease fencing','PENDING')",
                   (job_id, event_id, environ["SAFARHUB_ENV"]))
    effects = []

    def reclaimed(*_args):
        with connect() as db:
            db.execute("UPDATE replay_jobs SET lease_token=%s,lease_until=now()+interval '60 seconds' "
                       "WHERE job_id=%s AND status='RUNNING'", (replacement_token, job_id))
        return True

    assert execute_one(connect, lambda *_: {"evidence": {"id": str(evidence_id), "scope": "source-1"}},
                       lambda *_: effects.append(True), environment=environ["SAFARHUB_ENV"],
                       actor_authorize=reclaimed)
    with connect() as db:
        status, token = db.execute("SELECT status,lease_token FROM replay_jobs WHERE job_id=%s", (job_id,)).fetchone()
        assert (status, token) == ("RUNNING", replacement_token)
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 0
    cleanup_replay(event_id, evidence_id, job_id)
    assert effects == []


@pytest.mark.parametrize("revoke_at", ["second-read", "projection-gate"])
def test_replay_rejects_evidence_revoked_during_runtime_handler(monkeypatch, revoke_at):
    clean_pending()
    from safarhub_catalog import runtime

    event_id, evidence_id, job_id = uuid4(), uuid4(), uuid4()
    event = terminal_event(event_id, evidence_id)
    with connect() as db:
        db.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                   "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
        db.execute("INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,status) "
                   "VALUES (%s,%s,'ta-catalog','test-operator',%s,'second gate check','PENDING')",
                   (job_id, event_id, environ["SAFARHUB_ENV"]))
    evidence = {"id": str(evidence_id), "scope": "source-1", "text": "not a ride",
                "authored_at": datetime.now(UTC).isoformat(), "received_at": datetime.now(UTC).isoformat(),
                "timezone": "UTC", "ai_allowed": False}
    responses = ([{"evidence": evidence}, {"evidence": None}] if revoke_at == "second-read" else
                 [{"evidence": evidence}, {"evidence": evidence}, {"ids": []}])
    responses = iter(responses)
    monkeypatch.setattr(runtime, "raw_request", lambda *_args: next(responses))

    assert execute_one(connect, runtime.raw_request,
                       lambda db, item: runtime.handle(db, item, strict_replay=True),
                       environment=environ["SAFARHUB_ENV"], actor_authorize=lambda *_: True)
    with connect() as db:
        assert db.execute("SELECT status,error_code FROM replay_jobs WHERE job_id=%s", (job_id,)).fetchone() == (
            "REJECTED", "EVIDENCE_INACTIVE")
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_id=%s", (event_id,)).fetchone()[0] == 0
    cleanup_replay(event_id, evidence_id, job_id)
