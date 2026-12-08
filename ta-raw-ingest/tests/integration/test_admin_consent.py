from os import environ
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from safarhub_raw_ingest import admin_api
from safarhub_raw_ingest.authorization import register_fixture_source, check
from safarhub_raw_ingest.ingest import persist_observation
from safarhub_contracts.internal_http import ServiceError
from safarhub_raw_ingest.source_permissions import opaque
from safarhub_raw_ingest.source_permissions import grant
from safarhub_telegram_listener.source import build_synthetic_event
from datetime import datetime, timedelta, timezone
from time import sleep


@pytest.fixture
def database():
    with psycopg.connect(host="postgres", dbname="safarhub", user="raw_app",
                        password=Path("/run/secrets/raw_app").read_text()) as connection:
        try:
            yield connection
        finally:
            connection.rollback()


def test_scoped_import_preview_apply_is_revision_bound_and_idempotent(database, monkeypatch):
    chat_id = -100123456789 - int(uuid4().int % 100000)
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "synthetic-owner-test")
    monkeypatch.delenv("TELEGRAM_AI_PERMISSION_REF", raising=False)
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": str(opaque("chat", chat_id))}],
    })
    source_id = str(opaque("chat", chat_id))
    database.execute("SELECT 1")
    preview = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": source_id, "records": [{"user_id": 987654321, "ai": False}],
            "reason": "signed consent form", "idempotency_key": f"preview-{uuid4().hex}",
    }, "ignored")
    assert preview["counts"] == {"added": 1, "updated": 0, "unchanged": 0}

    request = {"source_id": source_id, "preview_id": preview["preview_id"],
               "payload_hash": preview["payload_hash"], "if_match": f'"{preview["payload_hash"]}"',
               "idempotency_key": "apply-1"}
    first = admin_api.dispatch(database, "/admin/import/apply", request, "ignored")
    second = admin_api.dispatch(database, "/admin/import/apply", request, "ignored")

    subject = opaque("subject", 987654321)
    assert first == second
    assert database.execute("SELECT revision,purposes FROM source_authorizations "
                            "WHERE source_id=%s AND subject_ref=%s",
                            (source_id, subject)).fetchone() == (1, ["COLLECT", "PUBLISH"])


def test_import_apply_requires_preview_precondition_and_conflicts_on_key_reuse(database, monkeypatch):
    chat_id, user_id = -100123400002, 987123457
    source_id = str(opaque("chat", chat_id))
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "synthetic-owner-test")
    monkeypatch.delenv("TELEGRAM_AI_PERMISSION_REF", raising=False)
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": source_id}],
    })
    preview = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": source_id, "records": [{"user_id": user_id, "ai": False}],
        "reason": "signed consent form", "idempotency_key": f"preview-apply-contract-{uuid4().hex}",
    }, "ignored")
    request = {"source_id": source_id, "preview_id": preview["preview_id"],
               "payload_hash": preview["payload_hash"],
               "if_match": f'"{preview["payload_hash"]}"', "idempotency_key": f"apply-contract-{uuid4().hex}"}
    first = admin_api.dispatch(database, "/admin/import/apply", request, "ignored")
    replay = admin_api.dispatch(database, "/admin/import/apply", request, "ignored")

    assert first == replay
    with pytest.raises(Exception) as error:
        admin_api.dispatch(database, "/admin/import/apply", {**request, "idempotency_key": "different-key"},
                           "ignored")
    assert getattr(error.value, "code", None) == "conflict"


def test_import_rejects_source_outside_current_grant(database, monkeypatch):
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": str(uuid4())}],
    })
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/import/preview", {
            "source_id": str(uuid4()), "records": [{"user_id": 123456789, "ai": False}],
            "reason": "signed consent form", "idempotency_key": "preview-2",
        }, "ignored")
    assert error.value.code == "scope"


def test_import_apply_rejects_preview_after_grant_revision_changes(database, monkeypatch):
    chat_id, user_id = -100123400001, 987123456
    source_id = str(opaque("chat", chat_id))
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "synthetic-owner-test")
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": source_id}],
    })
    database.execute("SELECT 1")
    preview = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": source_id, "records": [{"user_id": user_id, "ai": False}],
        "reason": "signed consent form", "idempotency_key": f"preview-stale-{uuid4().hex}",
    }, "ignored")
    grant(database, chat_id, user_id, ai_allowed=False)
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/import/apply", {
            "source_id": source_id, "preview_id": preview["preview_id"],
            "payload_hash": preview["payload_hash"], "if_match": f'"{preview["payload_hash"]}"',
            "idempotency_key": "apply-stale-grant",
        }, "ignored")
    assert error.value.code == "stale"


def test_import_apply_rejects_preview_when_current_source_proof_changes(database, monkeypatch):
    chat_id, user_id = -100123400003, 987123458
    source_id = str(opaque("chat", chat_id))
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "proof-before-preview")
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": source_id}],
    })
    preview = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": source_id, "records": [{"user_id": user_id, "ai": False}],
        "reason": "signed consent form", "idempotency_key": f"proof-change-preview-{uuid4().hex}",
    }, "ignored")
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "proof-after-preview")

    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/import/apply", {
            "source_id": source_id, "preview_id": preview["preview_id"],
            "payload_hash": preview["payload_hash"], "if_match": f'"{preview["payload_hash"]}"',
            "idempotency_key": "proof-change-apply",
        }, "ignored")

    assert error.value.code == "stale"


def test_apply_rechecks_expiry_and_retires_evidence_before_reconsent(database, monkeypatch):
    environment = environ["SAFARHUB_ENV"]
    chat_id, user_id = -100888700001, 76549871
    source, subject = opaque("chat", chat_id), opaque("subject", user_id)
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "panel-expiry-proof")
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environment, "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environment,
                    "scope_type": "source", "scope_id": str(source)}],
    })
    grant(database, chat_id, user_id, ai_allowed=False)
    database.execute("UPDATE source_authorizations SET expires_at=now()+interval '1 second' "
                     "WHERE source_id=%s AND subject_ref=%s", (source, subject))
    at = datetime.now(timezone.utc)
    event = build_synthetic_event(source, subject, "panel-expiry-message", "synthetic ride", at, environment)
    version = persist_observation(database, event, environment=environment, at=at)
    records = [{"user_id": user_id, "ai": False}]
    preview = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": str(source), "records": records, "reason": "confirm current consent",
        "idempotency_key": f"panel-expiry-before-{uuid4().hex}",
    }, "ignored")
    assert preview["counts"]["unchanged"] == 1
    sleep(1.1)
    unchanged_request = {"source_id": str(source), "preview_id": preview["preview_id"],
                         "payload_hash": preview["payload_hash"],
                         "if_match": f'"{preview["payload_hash"]}"',
                         "idempotency_key": f"panel-expiry-apply-{uuid4().hex}"}
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/import/apply", unchanged_request, "ignored")
    assert error.value.code == "stale"

    refreshed = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": str(source), "records": records, "reason": "confirm current consent",
        "idempotency_key": f"panel-expiry-after-{uuid4().hex}",
    }, "ignored")
    assert refreshed["counts"]["updated"] == 1
    response = admin_api.dispatch(database, "/admin/import/apply", {
        "source_id": str(source), "preview_id": refreshed["preview_id"],
        "payload_hash": refreshed["payload_hash"], "if_match": f'"{refreshed["payload_hash"]}"',
        "idempotency_key": f"panel-expiry-renew-{uuid4().hex}",
    }, "ignored")

    assert response["status"] == "applied"
    assert database.execute("SELECT revoked_at IS NOT NULL,encrypted_content FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (True, None)
    assert check(database, subject, source, "panel-expiry-message", "PUBLISH", datetime.now(timezone.utc),
                 environment).allowed


def test_apply_rechecks_preview_expiry_after_subject_lock(database, monkeypatch):
    chat_id, user_id = -100888700099, 76549872
    source_id = str(opaque("chat", chat_id))
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "preview-lock-expiry-proof")
    environment = environ["SAFARHUB_ENV"]
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environment, "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environment,
                    "scope_type": "source", "scope_id": source_id}],
    })
    preview = admin_api.dispatch(database, "/admin/import/preview", {
        "source_id": source_id, "records": [{"user_id": user_id, "ai": False}],
        "reason": "verify lock-time expiry", "idempotency_key": f"lock-expiry-{uuid4().hex}",
    }, "ignored")
    original_lock = admin_api.lock_subject

    def expire_preview_after_subject_lock(connection, *args):
        original_lock(connection, *args)
        connection.execute("UPDATE admin_import_previews SET expires_at=now()-interval '1 second' "
                           "WHERE preview_id=%s", (preview["preview_id"],))

    monkeypatch.setattr(admin_api, "lock_subject", expire_preview_after_subject_lock)

    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/import/apply", {
            "source_id": source_id, "preview_id": preview["preview_id"],
            "payload_hash": preview["payload_hash"], "if_match": f'"{preview["payload_hash"]}"',
            "idempotency_key": f"lock-expiry-apply-{uuid4().hex}",
        }, "ignored")

    assert error.value.code == "stale"
    assert database.execute("SELECT consumed_at FROM admin_import_previews WHERE preview_id=%s",
                            (preview["preview_id"],)).fetchone() == (None,)


def test_allowlisted_source_without_grants_is_visible_for_first_import(database, monkeypatch):
    chat_id = -100999000001
    source = opaque("chat", chat_id)
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": str(source)}],
    })
    database.execute("SELECT 1")

    result = admin_api.dispatch(database, "/admin/sources", {}, "ignored")

    assert len(result["sources"]) == 1
    assert result["sources"][0]["source_id"] == str(source)
    assert result["sources"][0]["active_grants"] == "0"
    assert result["sources"][0]["last_matched_update"] == "Mos xabar yo‘q"
    assert result["sources"][0]["last_update"] == "Xabar kelmagan"


def test_source_member_metadata_normalizes_infinite_grant_timestamps(database, monkeypatch):
    chat_id = -100999000011
    source, subject = opaque("chat", chat_id), uuid4()
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "synthetic-member-infinity-test")
    proof = admin_api.source_proof()
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environ["SAFARHUB_ENV"], "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environ["SAFARHUB_ENV"],
                    "scope_type": "source", "scope_id": str(opaque("chat", chat_id))}],
    })
    database.execute("""INSERT INTO source_authorizations
        (source_id,subject_ref,environment,revision,effective_at,collection_epoch,purposes,proof_ref)
        VALUES (%s,%s,%s,1,'-infinity','-infinity',ARRAY['COLLECT','PUBLISH'],%s)""",
        (source, subject, environ["SAFARHUB_ENV"], proof))

    result = admin_api.dispatch(database, "/admin/sources", {"source_id": str(opaque("chat", chat_id))}, "ignored")

    assert result["sources"][0]["effective_at"] == "—"
    assert result["sources"][0]["expires_at"] == "Cheklanmagan"


def test_revoke_withdraws_current_gate_and_replays_atomically(database, monkeypatch):
    environment = environ["SAFARHUB_ENV"]
    chat_id = -100999000002
    source, subject = opaque("chat", chat_id), opaque("subject", 7654321)
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environment, "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environment,
                    "scope_type": "source", "scope_id": str(source)}],
    })
    register_fixture_source(database, source, subject, environment)
    database.execute("UPDATE source_authorizations SET purposes=ARRAY['COLLECT','PUBLISH','AI_PROCESS'],"
                     "ai_proof_ref='fixture-ai' WHERE source_id=%s AND subject_ref=%s", (source, subject))
    at = datetime.now(timezone.utc)
    event = build_synthetic_event(source, subject, "owner-revoke-1", "synthetic advert", at, environment)
    version = persist_observation(database, event, environment=environment, at=at)
    database.execute("SELECT 1")
    ai_payload = {"source_id": str(source), "subject_ref": str(subject), "revision": "1",
                  "if_match": '"1"', "reason_code": "ai_consent_revoke", "reason": "member declined AI use",
                  "purpose": "AI_PROCESS", "idempotency_key": "revoke-ai-1"}
    ai_result = admin_api.dispatch(database, "/admin/revoke", ai_payload, "ignored")
    assert ai_result == {"status": "revoked", "revision": 2}
    assert check(database, subject, source, "owner-revoke-1", "PUBLISH", at, environment).allowed
    assert not check(database, subject, source, "owner-revoke-1", "AI_PROCESS", at, environment).allowed
    assert database.execute("SELECT revoked_at IS NULL,encrypted_content IS NOT NULL FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (True, True)
    payload = {"source_id": str(source), "subject_ref": str(subject), "revision": "2",
               "if_match": '"2"', "reason_code": "consent_revoke", "reason": "member withdrew consent",
               "purpose": "all", "idempotency_key": "revoke-2"}

    first = admin_api.dispatch(database, "/admin/revoke", payload, "ignored")
    replay = admin_api.dispatch(database, "/admin/revoke", payload, "ignored")

    assert first == {"status": "revoked", "revision": 3}
    assert replay["replayed"] is True
    assert not check(database, subject, source, "owner-revoke-1", "PUBLISH", at, environment).allowed
    assert database.execute("SELECT revoked_at IS NOT NULL,encrypted_content FROM message_versions WHERE id=%s",
                            (version,)).fetchone() == (True, None)


def test_unknown_revoke_purpose_does_not_fall_through_to_full_erasure(database, monkeypatch):
    environment = environ["SAFARHUB_ENV"]
    chat_id = -100999000003
    source, subject = opaque("chat", chat_id), opaque("subject", 7654322)
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat_id))
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environment, "principal": "operator",
        "grants": [{"role": "SOURCE_ADMIN", "environment": environment,
                    "scope_type": "source", "scope_id": str(source)}],
    })
    register_fixture_source(database, source, subject, environment)
    payload = {"source_id": str(source), "subject_ref": str(subject), "revision": "1",
               "if_match": '"1"', "reason_code": "consent_revoke", "reason": "review request",
               "purpose": "PUBLISH_ONLY_MISTYPED", "idempotency_key": "revoke-unknown-purpose"}

    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/revoke", payload, "ignored")

    assert error.value.code == "invalid"
    assert database.execute("SELECT revoked_at,revision FROM source_authorizations WHERE source_id=%s "
                            "AND subject_ref=%s AND environment=%s", (source, subject, environment)).fetchone() == (None, 1)


def test_scoped_consent_audit_projection_omits_free_text(database, monkeypatch):
    environment = environ["SAFARHUB_ENV"]
    source, other_source, target, actor = uuid4(), uuid4(), uuid4(), uuid4()
    for source_id in (source, other_source):
        database.execute("""INSERT INTO admin_audit
            (audit_id,environment,actor_ref,target_ref,source_id,action,reason_code,reason,
             prior_revision,new_revision,idempotency_key,request_digest)
            VALUES (%s,%s,%s,%s,%s,'source_consent_revoke','CONSENT_REVOKED',
                    'private phone +998901234567',1,2,%s,'digest')""",
            (uuid4(), environment, actor, target, source_id, f"audit-{source_id}"))
    monkeypatch.setattr(admin_api, "_context", lambda *_: {
        "environment": environment, "principal": "auditor",
        "grants": [
            {"role": "AUDITOR", "environment": environment, "scope_type": "service", "scope_id": "raw"},
            {"role": "AUDITOR", "environment": environment, "scope_type": "source", "scope_id": str(source)},
        ],
    })

    result = admin_api.dispatch(database, "/admin/operations", {"action": "audit", "limit": 200}, "signed")

    assert len(result["actions"]) == 1
    assert result["actions"][0]["source_id"] == str(source)
    assert result["actions"][0]["reason_code"] == "CONSENT_REVOKED"
    assert "private phone" not in repr(result)
