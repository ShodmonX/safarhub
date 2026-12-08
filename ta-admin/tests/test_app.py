from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hmac import digest
import json
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import anyio
import httpx
import pytest
import psycopg
from starlette.testclient import TestClient

from safarhub_admin.app import _csv_cell, create_app
from safarhub_admin.auth import Operator, Session
from safarhub_admin.grants import Grant


class MemoryRepository:
    def __init__(self):
        self.password = "correct horse battery staple"
        self.active = True
        self.scope = {"dashboard": True}
        self.grants = (Grant("ACCESS_ADMIN", "test", "global", "*"), Grant("AUDITOR", "test", "global", "*"))
        self.sessions: dict[str, Session] = {}
        self.audit: list[tuple[str, str]] = []
        self.fail_health = False
        self.fail_session_lookup = False
        self.fail_operator_lookup = False
        self.oidc_states = {}
        self.mutations = []
        self.memberships = {"operator": {"dev", "test"}}

    def check_password(self, username: str, password: str, environment=None) -> Operator | None:
        if username == "operator" and password == self.password and self.active:
            return self.get_operator("operator", environment)
        return None

    def create_session(self, operator: Operator, session_id: str, csrf_token: str, expires_at):
        session = Session(session_id, operator.username, csrf_token, expires_at)
        self.sessions[session.session_id] = session
        return session

    def get_session(self, session_id: str, environment=None):
        if self.fail_session_lookup:
            raise RuntimeError("database unavailable")
        return self.sessions.get(session_id)

    def get_operator(self, username: str, environment=None):
        if self.fail_operator_lookup:
            raise RuntimeError("database unavailable")
        if not self.active or (environment and environment not in self.memberships.get(username, set())):
            return None
        grants = tuple(g for g in self.grants if not environment or g.environment == environment)
        return Operator(username, self.scope, grants)

    def rotate_session(self, prior_session_id, operator, session_id, csrf_token, expires_at, environment="dev"):
        if prior_session_id:
            self.sessions.pop(prior_session_id, None)
        session = Session(session_id, operator.username, csrf_token, expires_at)
        self.sessions[session_id] = session
        self.audit_event("login", operator.username)
        return session

    def revoke_session(self, session_id: str, username: str, environment="dev"):
        self.sessions.pop(session_id, None)
        self.audit_event("logout", username)

    def audit_event(self, action: str, username: str, environment="dev"):
        self.audit.append((action, username))

    def list_operators(self, environment, actor=None):
        return [{"username": "operator", "active": self.active, "version": 1, "grants": []}]

    def read_audit(self, limit=100, environment="dev"):
        return []

    def mutate_access(self, **kwargs):
        self.mutations.append(kwargs)
        return {"username": kwargs["username"], "version": kwargs["expected_version"] + 1, "action": kwargs["action"]}

    def store_oidc_state(self, state, nonce, verifier, binding, environment, expires_at):
        self.oidc_states[state] = {"nonce": nonce, "verifier": verifier, "binding": binding, "environment": environment, "expires_at": expires_at}

    def consume_oidc_state(self, state, binding, environment):
        transaction = self.oidc_states.get(state)
        if not transaction or transaction["binding"] != binding or transaction["environment"] != environment:
            return None
        return self.oidc_states.pop(state)

    def get_oidc_operator(self, issuer, subject, environment):
        if (issuer == "https://issuer.test" and subject == "fixture-subject"
                and environment in self.memberships.get("operator", set())):
            return self.get_operator("operator", environment)
        return None

    def health(self):
        if self.fail_health:
            raise RuntimeError("database unavailable")
        return True


@pytest.fixture
def repository():
    return MemoryRepository()


@pytest.fixture
def client(repository):
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    with TestClient(app, base_url="https://admin.test") as test_client:
        yield test_client


def login(client, password="correct horse battery staple"):
    page = client.get("/login")
    csrf = page.cookies.get("admin_login_csrf")
    origin = str(client.base_url).rstrip("/")
    return client.post(
        "/login",
        data={"username": "operator", "password": password, "csrf_token": csrf},
        headers={"Origin": origin, "Referer": f"{origin}/login"},
        follow_redirects=False,
    )


def test_successful_login_issues_rotated_http_only_session_and_uzbek_dashboard(client):
    response = login(client)

    assert response.status_code == 303
    cookie = response.cookies.get("admin_session")
    assert cookie and cookie != "session-id"
    assert "httponly" in response.headers["set-cookie"].lower()
    assert "samesite=lax" in response.headers["set-cookie"].lower()
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert "Bosh sahifa" in dashboard.text
    assert '<button class="refresh" type="submit">Yangilash</button>' in dashboard.text


def test_authenticated_owner_pages_call_both_signed_http_owners():
    repository = MemoryRepository()
    repository.grants = (
        Grant("REVIEWER", "test", "global", "*"),
        Grant("SOURCE_ADMIN", "test", "global", "*"),
    )
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "catalog_admin_url": "http://catalog-api:8080",
                      "raw_admin_url": "http://raw-api:8080"}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303

        catalog = client.get("/catalog")
        sources = client.get("/sources")

    assert catalog.status_code == 200 and "Reys katalogi" in catalog.text
    assert sources.status_code == 200 and "Manbalar va rozilik" in sources.text


def test_signed_bff_parse_history_follows_nonempty_catalog_evidence_link():
    evidence_id, source_id, subject_ref = uuid4(), uuid4(), uuid4()
    event_id, trip_id, origin_id, destination_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    raw_password = Path("/run/secrets/raw_migrator").read_text().strip()
    catalog_password = Path("/run/secrets/catalog_app").read_text().strip()
    with psycopg.connect(host="postgres", dbname="safarhub", user="raw_migrator",
                         password=raw_password) as raw_db:
        raw_db.execute("""INSERT INTO raw.source_authorizations
            (source_id,subject_ref,environment,revision,effective_at,purposes,proof_ref,collection_epoch)
            VALUES (%s,%s,'test',1,%s,ARRAY['PUBLISH'],'synthetic-fixture',%s)""",
            (source_id, subject_ref, now - timedelta(minutes=1), now - timedelta(minutes=1)))
        raw_db.execute("""INSERT INTO raw.message_versions
            (id,source_id,subject_ref,message_id,edit_revision,authorization_revision,authored_at,received_at,
             encrypted_content,content_hash,permission_ref)
            VALUES (%s,%s,%s,%s,1,1,%s,%s,'synthetic-ciphertext','a','synthetic-fixture')""",
            (evidence_id, source_id, subject_ref, f"synthetic-{event_id}", now, now))
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                         password=catalog_password) as catalog_db:
        catalog_db.execute("SET search_path TO catalog,pg_catalog")
        catalog_db.execute("INSERT INTO places(id,name,name_key) VALUES (%s,%s,%s),(%s,%s,%s)",
                           (origin_id, f"Origin {origin_id}", f"origin-{origin_id}",
                            destination_id, f"Destination {destination_id}", f"destination-{destination_id}"))
        catalog_db.execute("""INSERT INTO observations
            (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,service_day,
             authored_at,expires_at)
            VALUES (%s,0,%s,%s,%s,%s,'DATE','HIGH',current_date,%s,%s)""",
            (evidence_id, trip_id, subject_ref, origin_id, destination_id,
             now, now + timedelta(days=1)))
        catalog_db.execute("""INSERT INTO parse_attempts
            (attempt_id,event_id,evidence_id,method,parser_revision,result,audit_correlation)
            VALUES (%s,%s,%s,'RULES','test-rules','SUCCEEDED',%s)""",
            (uuid4(), event_id, evidence_id, uuid4()))

    repository = MemoryRepository()
    repository.grants = (
        Grant("OPS", "test", "service", "catalog"),
        Grant("OPS", "test", "source", str(source_id)),
    )
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "catalog_admin_url": "http://catalog-api:8080"}, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client:
            assert login(client).status_code == 303
            history = client.get("/api/admin/v1/parsing")
            assert history.status_code == 200
            attempt = next(row for row in history.json()["attempts"]
                           if row["evidence_id"] == str(evidence_id))
            catalog = client.get(attempt["catalog_url"])
            assert catalog.status_code == 200
            assert f"Origin {origin_id}" in catalog.text
            assert f"Destination {destination_id}" in catalog.text
    finally:
        with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                             password=catalog_password) as catalog_db:
            catalog_db.execute("SET search_path TO catalog,pg_catalog")
            catalog_db.execute("DELETE FROM parse_attempts WHERE event_id=%s", (event_id,))
            catalog_db.execute("DELETE FROM observations WHERE evidence_id=%s", (evidence_id,))
            catalog_db.execute("DELETE FROM places WHERE id=ANY(%s)", ([origin_id, destination_id],))
        with psycopg.connect(host="postgres", dbname="safarhub", user="raw_migrator",
                             password=raw_password) as raw_db:
            raw_db.execute("DELETE FROM raw.message_versions WHERE id=%s", (evidence_id,))
            raw_db.execute("DELETE FROM raw.source_authorizations WHERE source_id=%s AND subject_ref=%s "
                           "AND environment='test'", (source_id, subject_ref))


def test_signed_replay_bff_returns_followable_job_and_owner_denies_lost_source_scope():
    evidence_id, source_id, subject_ref, event_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    raw_password = Path("/run/secrets/raw_migrator").read_text().strip()
    catalog_password = Path("/run/secrets/catalog_app").read_text().strip()
    with psycopg.connect(host="postgres", dbname="safarhub", user="raw_migrator",
                         password=raw_password) as raw_db:
        raw_db.execute("""INSERT INTO raw.source_authorizations
            (source_id,subject_ref,environment,revision,effective_at,purposes,proof_ref,collection_epoch)
            VALUES (%s,%s,'test',1,%s,ARRAY['PUBLISH'],'synthetic-fixture',%s)""",
            (source_id, subject_ref, now - timedelta(minutes=1), now - timedelta(minutes=1)))
        raw_db.execute("""INSERT INTO raw.message_versions
            (id,source_id,subject_ref,message_id,edit_revision,authorization_revision,authored_at,received_at,
             encrypted_content,content_hash,permission_ref)
            VALUES (%s,%s,%s,%s,1,1,%s,%s,'synthetic-ciphertext','b','synthetic-fixture')""",
            (evidence_id, source_id, subject_ref, f"synthetic-replay-{event_id}", now, now))
    envelope = {"event_id": str(event_id), "event_type": "raw.message_persisted.v1", "schema_version": 1,
                "occurred_at": now.isoformat(), "producer": "ta-raw-ingest", "environment": "test",
                "aggregate": {"type": "MessageVersion", "id": str(evidence_id), "version": 1},
                "correlation_id": str(uuid4()), "causation_id": None, "source_authorization_revision": 1,
                "payload": {"raw_version_id": str(evidence_id), "authorization_revision": 1,
                            "content_hash": "b" * 64}}
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                         password=catalog_password) as catalog_db:
        catalog_db.execute("""INSERT INTO dead_letter_events
            (event_id,consumer,envelope,failure_reason,delivery_attempt)
            VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)""", (event_id, json.dumps(envelope)))

    repository = MemoryRepository()
    repository.grants = (
        Grant("OPS", "test", "service", "catalog"),
        Grant("OPS", "test", "source", str(source_id)),
    )
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "catalog_admin_url": "http://catalog-api:8080"}, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client:
            assert login(client).status_code == 303
            session = repository.sessions[client.cookies.get("admin_session")]
            response = client.post("/api/admin/v1/owner/operations", data={
                "csrf_token": session.csrf_token, "action": "replay", "event_id": str(event_id),
                "reason": "synthetic replay BFF check",
            }, headers={"Origin": "https://admin.test", "If-Match": '"0"',
                        "Idempotency-Key": f"bff-replay-{event_id}"})
            assert response.status_code == 202
            assert response.headers["location"] == response.json()["status_url"]
            job_id = response.json()["job_id"]
            with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                                 password=catalog_password) as catalog_db:
                catalog_db.execute("UPDATE replay_jobs SET status='SUCCEEDED',finished_at=now() WHERE job_id=%s",
                                   (job_id,))
            terminal = client.get(response.headers["location"])
            assert terminal.status_code == 200 and terminal.json()["status"] == "SUCCEEDED"
            repository.grants = (Grant("OPS", "test", "service", "catalog"),)
            denied = client.get(response.headers["location"])
            assert denied.status_code == 404 and denied.json()["error"] == "not_found"
    finally:
        with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                             password=catalog_password) as catalog_db:
            catalog_db.execute("""UPDATE replay_jobs SET status='FAILED',error_code='TEST_CLEANUP',
                finished_at=now(),lease_token=NULL,lease_until=NULL WHERE event_id=%s""", (event_id,))
            catalog_db.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))
        with psycopg.connect(host="postgres", dbname="safarhub", user="raw_migrator",
                             password=raw_password) as raw_db:
            raw_db.execute("DELETE FROM raw.message_versions WHERE id=%s", (evidence_id,))
            raw_db.execute("DELETE FROM raw.source_authorizations WHERE source_id=%s AND subject_ref=%s "
                           "AND environment='test'", (source_id, subject_ref))


def test_authenticated_owner_bff_write_reaches_catalog_and_replays_idempotently():
    repository = MemoryRepository()
    repository.grants = (Grant("ROUTE_EDITOR", "test", "global", "*"),)
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "catalog_admin_url": "http://catalog-api:8080",
                      "raw_admin_url": "http://raw-api:8080"}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        session = repository.sessions[client.cookies.get("admin_session")]
        suffix = uuid4().hex
        request = {"csrf_token": session.csrf_token, "action": "alias",
                   "name": f"BFF Place {suffix}", "alias": f"BFF Alias {suffix}",
                   "reason": "synthetic BFF owner integration"}
        headers = {"Origin": "https://admin.test", "Referer": "https://admin.test/routes",
                   "If-Match": '"0"', "Idempotency-Key": f"bff-alias-{suffix}"}

        first = client.post("/api/admin/v1/owner/routes", data=request, headers=headers)
        replay = client.post("/api/admin/v1/owner/routes", data=request, headers=headers)

    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    assert first.json()["alias"] == request["alias"]


def test_replay_enqueue_returns_accepted_location_and_scoped_status_resource():
    from safarhub_admin.owner_api import OwnerServiceError

    repository = MemoryRepository()
    repository.grants = (Grant("OPS", "test", "global", "*"),)
    job_id = str(uuid4())
    calls = []

    def owner_call(owner, route, payload, principal):
        calls.append((owner, route, payload, principal.username))
        if payload.get("action") == "replay":
            return {"job_id": job_id, "status": "PENDING", "existing": False,
                    "status_url": f"/api/admin/v1/operations/replay/{job_id}"}
        if payload == {"action": "replay-status", "job_id": job_id}:
            return {"job_id": job_id, "event_id": str(uuid4()), "status": "SUCCEEDED",
                    "error_code": None}
        raise OwnerServiceError("not_found", 404)

    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": owner_call}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        session = repository.sessions[client.cookies.get("admin_session")]
        response = client.post("/api/admin/v1/owner/operations", data={
            "csrf_token": session.csrf_token, "action": "replay", "event_id": str(uuid4()),
            "reason": "retry selected event",
        }, headers={"Origin": "https://admin.test", "If-Match": '"0"',
                    "Idempotency-Key": "bff-replay-test"})
        assert response.status_code == 202
        assert response.headers["location"] == f"/api/admin/v1/operations/replay/{job_id}"
        assert response.json()["status_url"] == response.headers["location"]
        status = client.get(response.headers["location"])
        assert status.status_code == 200
        assert status.json()["status"] == "SUCCEEDED"
        assert calls[-1] == ("catalog", "/admin/operations",
                             {"action": "replay-status", "job_id": job_id}, "operator")

        denied = client.get(f"/api/admin/v1/operations/replay/{uuid4()}")
        assert denied.status_code == 404


@pytest.mark.parametrize(("error_code", "status"), [("not_found", 404), ("owner_unavailable", 503)])
def test_review_detail_owner_error_keeps_real_http_status(error_code, status):
    from safarhub_admin.owner_api import OwnerServiceError

    source_id = uuid4()
    repository = MemoryRepository()
    repository.grants = (Grant("REVIEWER", "test", "source", str(source_id)),)

    def owner_call(*_):
        raise OwnerServiceError(error_code, status)

    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": owner_call}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        response = client.get(f"/api/admin/v1/reviews?case_ref={uuid4()}&offer_index=0")
    assert response.status_code == status
    assert response.json()["error"] == error_code


def test_operations_bff_rejects_retention_for_scoped_ops_and_auditor():
    repository = MemoryRepository()
    repository.grants = (
        Grant("OPS", "test", "source", str(uuid4())),
        Grant("AUDITOR", "test", "service", "catalog"),
    )
    calls = []
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": lambda *args: calls.append(args) or {"removed": 1}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        session = repository.sessions[client.cookies.get("admin_session")]
        response = client.post("/api/admin/v1/owner/operations", data={
            "csrf_token": session.csrf_token, "action": "audit-retention",
        }, headers={"Origin": "https://admin.test", "Referer": "https://admin.test/operations",
                    "If-Match": '"0"', "Idempotency-Key": "retention-denied"})

    assert response.status_code == 400
    assert response.json() == {"error": "invalid_action"}
    assert calls == []


def test_booking_driver_review_control_requires_exact_capability_and_pending_state():
    repository = MemoryRepository()
    repository.grants = (Grant("BOOKING_SUPPORT", "test", "global", "*"),)
    challenges = [
        {"challenge_id": str(uuid4()), "revision": 1, "expires_at": "2030-01-01T00:00:00+00:00",
         "verified": False, "proof_reviewed": False, "review_state": "PENDING"},
        {"challenge_id": str(uuid4()), "revision": 1, "expires_at": "2030-01-01T00:00:00+00:00",
         "verified": False, "proof_reviewed": False, "review_state": "LEGACY_APPROVED"},
    ]
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": lambda *_: {"driver_challenges": challenges}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        global_support = client.get("/booking")
    assert global_support.status_code == 200
    assert 'name="action" value="review_driver"' not in global_support.text

    repository.grants += (Grant("BOOKING_SUPPORT", "test", "service", "booking.driver_review"),)
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": lambda *_: {"driver_challenges": challenges}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        explicit_capability = client.get("/booking")
    assert explicit_capability.status_code == 200
    assert explicit_capability.text.count('name="action" value="review_driver"') == 1


def test_authenticated_owner_bff_raw_import_applies_and_replays_idempotently():
    identity_key = Path("/run/secrets/telegram_identity").read_bytes().strip()
    group_id = -99009900101
    source_id = str(UUID(bytes=digest(identity_key, f"chat:{group_id}".encode(), "sha256")[:16], version=4))
    repository = MemoryRepository()
    repository.grants = (Grant("SOURCE_ADMIN", "test", "global", "*"),)
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "raw_admin_url": "http://raw-api:8080"}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        session = repository.sessions[client.cookies.get("admin_session")]
        suffix = uuid4().hex
        preview_key = f"bff-preview-{suffix}"
        preview_form = {"csrf_token": session.csrf_token, "action": "preview", "source_id": source_id,
                        "records": json.dumps([{"user_id": 765000000 + uuid4().int % 1000000, "ai": False}]),
                        "reason": "synthetic consent import", "idempotency_key": preview_key}
        base_headers = {"Origin": "https://admin.test", "Referer": "https://admin.test/sources",
                        "If-Match": '"0"'}
        preview = client.post("/api/admin/v1/owner/import-preview", data=preview_form,
                              headers={**base_headers, "Idempotency-Key": preview_key})
        assert preview.status_code == 200, preview.text
        result = preview.json()
        apply_key = f"bff-apply-{suffix}"
        apply_form = {"csrf_token": session.csrf_token, "action": "apply", "source_id": source_id,
                      "preview_id": result["preview_id"], "payload_hash": result["payload_hash"]}
        apply_headers = {**base_headers, "If-Match": f'"{result["payload_hash"]}"',
                         "Idempotency-Key": apply_key}

        first = client.post("/api/admin/v1/owner/import-apply", data=apply_form, headers=apply_headers)
        replay = client.post("/api/admin/v1/owner/import-apply", data=apply_form, headers=apply_headers)

    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    assert first.json()["status"] == "applied"


def test_dashboard_activates_links_for_environment_scoped_owner_roles(repository):
    repository.grants = (Grant("REVIEWER", "test", "source", "opaque-source"),
                         Grant("ROUTE_EDITOR", "test", "route", "opaque-route"))
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        dashboard = client.get("/")
        assert 'href="/reviews"' in dashboard.text
        assert 'href="/catalog"' in dashboard.text
        assert 'href="/routes"' in dashboard.text
        assert 'href="/sources"' not in dashboard.text


def test_parser_booking_and_release_pages_use_grants_and_owner_snapshots(repository):
    repository.grants = (
        Grant("OPS", "test", "service", "catalog"),
        Grant("BOOKING_SUPPORT", "test", "service", "booking"),
        Grant("RELEASE_APPROVER", "test", "service", "ta-raw-ingest"),
    )
    calls = []
    def owner_call(owner, route, payload, principal):
        calls.append((owner, route, payload))
        if route == "/admin/parsing":
            return {"attempts": [{"event_id": "e", "evidence_id": "x", "method": "RULES",
                                  "provider": None, "model": None, "result": "SKIPPED",
                                  "error_code": "RULES_NO_MATCH", "latency_ms": 4,
                                  "input_tokens": None, "output_tokens": None,
                                  "cost_micros": None, "has_trip": False, "has_review": True}]}
        if route == "/admin/booking":
            return {"bookings": [{"reservation_id": "r", "trip_id": "t", "count": 1,
                                  "state": "CONFIRMED", "version": 2, "expires_at": "—",
                                  "driver_accepted": True, "passenger_accepted": True,
                                  "executed": False, "disputes": 0,
                                  "notifications_pending": 1, "notifications_failed": 0}]}
        return {"deployments": []}
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": owner_call}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        assert "AI ishlovi tarixi" in client.get("/parsing").text
        booking = client.get("/booking")
        assert booking.status_code == 200 and "CONFIRMED" in booking.text
        assert 'action" value="dispute"' in booking.text
        assert client.get("/releases").status_code == 200
    assert calls[0] == ("catalog", "/admin/parsing", {})
    assert calls[1][0:2] == ("booking", "/admin/booking")
    assert calls[2] == ("release", "/admin/status", {"services": ["ta-raw-ingest"]})


def test_scoped_audit_export_filters_and_neutralizes_formula_cells(repository):
    repository.grants = (Grant("AUDITOR", "test", "global", "*"),)
    repository.read_audit = lambda limit=100, environment="test": [
        {"id": 1, "action": "other", "username": "operator", "subject_ref": "abc",
         "actor_ref": None, "request_ref": None, "reason_code": "safe_reason", "outcome": "success",
         "prior_version": 1, "new_version": 2, "details": {"scope_type": "=1+1"},
         "occurred_at": "2026-11-22T00:00:00+00:00"},
        {"id": 2, "action": "login", "username": "operator", "subject_ref": None,
         "actor_ref": None, "request_ref": None, "reason_code": None, "outcome": "success",
         "prior_version": None, "new_version": None, "details": {},
         "occurred_at": "2026-11-20T00:00:00+00:00"},
    ]
    app = create_app({"environment": "test", "testing": True,
                      "owner_call": lambda *_args: {"actions": []}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        exported = client.get("/api/admin/v1/audit.csv?action=other&since=2026-11-22")
        assert exported.status_code == 200
        assert "'=1+1" in exported.text
        assert "login" not in exported.text
        assert "text/csv" in exported.headers["content-type"]
    assert _csv_cell("\t@SUM(A1:A2)") == "'\t@SUM(A1:A2)"


def test_owner_page_reports_unavailable_without_rendering_mutation_form(repository):
    repository.grants = (Grant("REVIEWER", "test", "global", "*"),)
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": lambda *_: (_ for _ in ()).throw(RuntimeError("offline"))}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        response = client.get("/reviews")
        assert response.status_code == 503
        assert "Xizmat hozircha mavjud emas" in response.text
        assert "name=\"reason\"" not in response.text


def test_review_mutation_forwards_urlencoded_form_with_csrf_cas_and_current_actor(repository):
    repository.grants = (Grant("REVIEWER", "test", "source", "opaque-source"),)
    calls = []
    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": lambda owner, route, payload, principal:
                          calls.append((owner, route, payload, principal.username)) or
                          {"state": "REJECTED", "revision": 2}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        response = client.post(
            "/api/admin/v1/owner/reviews",
            data={"csrf_token": client.cookies["admin_csrf"], "action": "decide",
                  "case_ref": "opaque-case", "offer_index": "0", "revision": "1",
                  "state": "REJECTED", "reason": "duplicate advert"},
            headers={"Origin": "https://admin.test", "If-Match": '"1"',
                     "Idempotency-Key": "review-1"},
        )
    assert response.status_code == 200
    assert calls == [("catalog", "/admin/reviews", {
        "action": "decide", "case_ref": "opaque-case", "offer_index": "0", "revision": "1",
        "state": "REJECTED", "reason": "duplicate advert", "if_match": '"1"',
        "idempotency_key": "review-1",
    }, "operator")]


def test_failed_login_does_not_create_a_session_or_echo_password(client, repository):
    response = login(client, "wrong-password")

    assert response.status_code == 401
    assert "wrong-password" not in response.text
    assert repository.sessions == {}
    assert repository.audit == [("login_failed", "operator")]


def test_anonymous_request_is_denied_and_dashboard_api_requires_login(client):
    assert client.get("/", follow_redirects=False).status_code == 303
    assert client.get("/api/admin/v1/me").status_code == 401


def test_login_post_without_csrf_token_is_rejected(client, repository):
    response = client.post("/login", data={"username": "operator", "password": repository.password})

    assert response.status_code == 403
    assert repository.sessions == {}


def test_reauthentication_revokes_the_previous_session_token(client, repository):
    first_login = login(client)
    first_session_id = first_login.cookies["admin_session"]
    first_csrf_token = client.cookies["admin_csrf"]

    second_login = login(client)
    second_session_id = second_login.cookies["admin_session"]

    assert second_login.status_code == 303
    assert second_session_id != first_session_id
    assert first_session_id not in repository.sessions
    assert second_session_id in repository.sessions
    replay_app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    with TestClient(replay_app, base_url="https://admin.test") as replay_client:
        replay_client.cookies.set("admin_session", first_session_id)
        replay = replay_client.get("/api/admin/v1/me")
    assert replay.status_code == 401
    assert first_csrf_token != client.cookies["admin_csrf"]


def test_logout_invalidates_server_session(client, repository):
    login(client)
    csrf = client.cookies.get("admin_csrf")
    response = client.post("/logout", data={"csrf_token": csrf}, headers={"Origin": "https://admin.test"}, follow_redirects=False)

    assert response.status_code == 303
    assert client.get("/api/admin/v1/me").status_code == 401
    assert repository.sessions == {}
    assert repository.audit[-1] == ("logout", "operator")


@pytest.mark.parametrize("failure", ["session", "operator"])
def test_logout_lookup_outage_preserves_token_for_replay_after_recovery(client, repository, failure):
    login(client)
    session_id = client.cookies["admin_session"]
    csrf_token = client.cookies["admin_csrf"]
    setattr(repository, f"fail_{failure}_lookup", True)

    outage = client.post(
        "/logout", data={"csrf_token": csrf_token}, headers={"Origin": "https://admin.test"},
        follow_redirects=False,
    )

    assert outage.status_code == 503
    assert "admin_session" not in outage.headers.get("set-cookie", "")
    assert session_id in repository.sessions
    setattr(repository, f"fail_{failure}_lookup", False)
    assert client.get("/api/admin/v1/me").status_code == 200

    replay = client.post(
        "/logout", data={"csrf_token": csrf_token}, headers={"Origin": "https://admin.test"},
        follow_redirects=False,
    )
    assert replay.status_code == 303
    assert session_id not in repository.sessions


def test_opening_login_page_does_not_replace_active_dashboard_csrf(client):
    login(client)
    session_csrf = client.cookies["admin_csrf"]

    client.get("/login")
    dashboard = client.get("/")
    assert client.cookies["admin_csrf"] == session_csrf
    csrf_form_value = dashboard.text.split('name="csrf_token" value="', 1)[1].split('"', 1)[0]
    assert csrf_form_value == session_csrf

    response = client.post(
        "/logout", data={"csrf_token": csrf_form_value}, headers={"Origin": "https://admin.test"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_session_cookie_is_secure_for_https_requests(repository):
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    with TestClient(app, base_url="https://testserver") as secure_client:
        response = login(secure_client)

    assert response.status_code == 303
    set_cookies = "\n".join(response.headers.get_list("set-cookie")).lower()
    assert "admin_session=" in set_cookies
    assert "secure" in set_cookies


def test_protected_request_checks_operator_revocation_and_current_scope(client, repository):
    login(client)
    assert client.get("/api/admin/v1/me").json()["scope"] == ["dashboard"]

    repository.scope = {}
    assert client.get("/api/admin/v1/me").json()["scope"] == []
    assert client.get("/", follow_redirects=False).status_code == 200
    repository.active = False
    assert client.get("/api/admin/v1/me").status_code == 401


def test_dev_dashboard_still_requires_legacy_dashboard_scope():
    repository = MemoryRepository()
    repository.scope = {}
    app = create_app({"environment": "dev", "testing": True, "health_probes": {}}, repository)
    with TestClient(app, base_url="http://admin.test") as client:
        login(client)
        assert client.get("/", follow_redirects=False).status_code == 403


def test_ordinary_operator_cannot_read_access_or_audit_pages(client, repository):
    login(client)
    repository.grants = ()

    assert client.get("/api/admin/v1/access").status_code == 403
    assert client.get("/access").status_code == 403
    assert client.get("/api/admin/v1/audit").status_code == 403
    assert client.get("/audit").status_code == 403


def test_access_mutation_requires_csrf_idempotency_and_current_version(client, repository):
    from urllib.parse import urlencode

    login(client)
    form = {
        "version": "1", "action": "disable", "reason_code": "access_review",
        "role": "OPS", "scope_type": "source", "scope_id": "source-1",
    }
    origin = str(client.base_url).rstrip("/")

    denied = client.post(
        "/api/admin/v1/access/someone", data=form,
        headers={"Origin": origin, "Idempotency-Key": "disable-someone"},
    )
    assert denied.status_code == 403
    assert repository.mutations == []

    csrf = client.cookies["admin_csrf"]
    missing_match = client.post(
        "/api/admin/v1/access/someone", data={**form, "csrf_token": csrf},
        headers={"Origin": origin, "Idempotency-Key": "disable-someone"},
    )
    assert missing_match.status_code == 428
    missing_reason = client.post(
        "/api/admin/v1/access/someone", data={"version": "1", "action": "disable", "csrf_token": csrf},
        headers={"Origin": origin, "If-Match": '"1"', "Idempotency-Key": "disable-someone"},
    )
    assert missing_reason.status_code == 422

    browser_payload = urlencode({**form, "csrf_token": csrf})
    accepted = client.post(
        "/api/admin/v1/access/someone", content=browser_payload,
        headers={
            "Origin": origin, "If-Match": '"1"', "Idempotency-Key": "disable-someone",
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        },
    )
    assert accepted.status_code == 200
    assert accepted.json()["version"] == 2
    assert repository.mutations[0]["expected_version"] == 1
    assert repository.mutations[0]["reason_code"] == "access_review"
    assert repository.mutations[0]["grant"] == Grant("ACCESS_ADMIN", "test", "global", "*")


def test_access_page_contains_reasoned_action_forms(client):
    login(client)

    page = client.get("/access")
    assert page.status_code == 200
    assert 'name="reason_code"' in page.text
    assert "If-Match" in page.text
    assert "Idempotency-Key" in page.text
    assert "body:new URLSearchParams(data)" in page.text


def test_scoped_access_admin_does_not_see_membership_lifecycle_controls(repository):
    repository.grants = (Grant("ACCESS_ADMIN", "test", "source", "source-1"),)
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        page = client.get("/access")

    assert page.status_code == 200
    assert 'value="disable"' not in page.text
    assert 'value="enable"' not in page.text


def test_oidc_callback_requires_initiating_browser_cookie_and_original_flow_succeeds(repository, monkeypatch):
    import safarhub_admin.app as admin_app

    config = {
        "environment": "test", "testing": True, "secure_cookies": True, "health_probes": {},
        "oidc": {
            "issuer": "https://issuer.test", "client_id": "fixture-client",
            "client_secret_file": "/unused-in-tests", "redirect_uri": "https://admin.test/auth/oidc/callback",
            "accepted_acr": {"urn:example:mfa"},
        },
        "oidc_exchange_code": lambda metadata, **kwargs: {"id_token": "fixture-token"},
    }
    monkeypatch.setattr(admin_app, "discover", lambda issuer, **kwargs: {
        "issuer": issuer, "authorization_endpoint": "https://issuer.test/authorize",
        "token_endpoint": "https://issuer.test/token", "jwks_uri": "https://issuer.test/keys",
    })
    monkeypatch.setattr(admin_app, "_load_jwks", lambda url, **kwargs: {"keys": []})
    monkeypatch.setattr(admin_app, "validate_id_token", lambda *args, **kwargs: {
        "issuer": "https://issuer.test", "subject": "fixture-subject", "claims": {},
    })
    app = create_app(config, repository)
    with TestClient(app, base_url="https://admin.test") as initiating_client:
        started = initiating_client.get("/auth/oidc/login", follow_redirects=False)
        assert started.status_code == 303
        assert "httponly" in started.headers["set-cookie"].lower()
        state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]

        with TestClient(app, base_url="https://admin.test") as other_client:
            rejected = other_client.get(
                "/auth/oidc/callback", params={"state": state, "code": "fixture-code"},
                follow_redirects=False,
            )
        assert rejected.status_code == 401
        assert state in repository.oidc_states

        repository.memberships["operator"].clear()
        unprovisioned = initiating_client.get(
            "/auth/oidc/callback", params={"state": state, "code": "fixture-code"},
            follow_redirects=False,
        )
        assert unprovisioned.status_code == 401

        repository.memberships["operator"].add("test")
        restarted = initiating_client.get("/auth/oidc/login", follow_redirects=False)
        second_state = parse_qs(urlsplit(restarted.headers["location"]).query)["state"][0]
        accepted = initiating_client.get(
            "/auth/oidc/callback", params={"state": second_state, "code": "fixture-code"},
            follow_redirects=False,
        )
        assert accepted.status_code == 303
        assert "admin_session=" in accepted.headers["set-cookie"]
        assert second_state not in repository.oidc_states


def test_oidc_redirect_uri_is_the_exact_callback_path():
    from safarhub_admin.app import _oidc_config

    oidc = {
        "issuer": "https://issuer.test", "client_id": "fixture-client",
        "client_secret_file": "/unused-in-tests", "redirect_uri": "https://admin.test/other/auth/oidc/callback",
        "accepted_acr": {"urn:example:mfa"},
    }

    assert _oidc_config({"testing": True, "oidc": oidc}, "test") is None


def test_expired_session_is_denied(client, repository):
    login(client)
    session_id = next(iter(repository.sessions))
    repository.sessions[session_id] = repository.sessions[session_id]._replace(expires_at=0)

    assert client.get("/api/admin/v1/me").status_code == 401


def test_login_is_rate_limited_after_bounded_failures(client, repository):
    for _ in range(6):
        response = login(client, "incorrect")
    assert response.status_code == 429
    assert repository.sessions == {}


def test_concurrent_failed_logins_reserve_attempts_before_password_checks(repository):
    check_barrier = threading.Barrier(5)

    class ConcurrentRepository(MemoryRepository):
        def check_password(self, username: str, password: str, environment=None):
            check_barrier.wait(timeout=5)
            return super().check_password(username, password, environment)

    repository = ConcurrentRepository()
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)

    def submit_bad_login(_index):
        with TestClient(app, base_url="https://admin.test") as client:
            return login(client, "incorrect").status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(submit_bad_login, range(6)))

    assert sorted(statuses) == [401, 401, 401, 401, 401, 429]


def test_concurrent_success_removes_only_its_own_login_reservation():
    check_barrier = threading.Barrier(5)

    class ConcurrentRepository(MemoryRepository):
        def check_password(self, username: str, password: str, environment=None):
            check_barrier.wait(timeout=5)
            return super().check_password(username, password, environment)

    repository = ConcurrentRepository()
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)

    def submit_login(password):
        with TestClient(app, base_url="https://admin.test") as client:
            return login(client, password).status_code

    passwords = ["incorrect"] * 4 + [repository.password]
    with ThreadPoolExecutor(max_workers=5) as pool:
        statuses = list(pool.map(submit_login, passwords))

    assert sorted(statuses) == [303, 401, 401, 401, 401]
    with TestClient(app, base_url="https://admin.test") as followup_client:
        assert login(followup_client, "incorrect").status_code == 401
    with TestClient(app, base_url="https://admin.test") as followup_client:
        assert login(followup_client, "incorrect").status_code == 429


def test_cancelled_login_expires_and_preserves_other_inflight_attempts(repository):
    now = [100.0]
    pending_started = threading.Event()
    release_pending = threading.Event()
    cancelled_started = threading.Event()
    release_cancelled = threading.Event()

    class ControlledRepository(MemoryRepository):
        def check_password(self, username: str, password: str, environment=None):
            if password == "pending":
                pending_started.set()
                release_pending.wait(timeout=4)
            elif password == "cancelled":
                cancelled_started.set()
                release_cancelled.wait(timeout=4)
            return super().check_password(username, password, environment)

    repository = ControlledRepository()
    app = create_app({
        "environment": "test", "testing": True, "health_probes": {},
        "monotonic_clock": lambda: now[0],
    }, repository)

    async def post_login(password):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://admin.test") as client:
            page = await client.get("/login")
            csrf_token = client.cookies.get("admin_login_csrf")
            return await client.post(
                "/login",
                data={"username": "operator", "password": password, "csrf_token": csrf_token},
                headers={"Origin": "https://admin.test", "Referer": "https://admin.test/login"},
                follow_redirects=False,
            )

    async def wait_for(event):
        assert await anyio.to_thread.run_sync(event.wait, 1)

    async def scenario():
        pending_task = asyncio.create_task(post_login("pending"))
        cancelled_task = None
        try:
            await wait_for(pending_started)
            cancelled_task = asyncio.create_task(post_login("cancelled"))
            await wait_for(cancelled_started)
            cancelled_task.cancel()
            release_cancelled.set()
            with pytest.raises(asyncio.CancelledError):
                await cancelled_task

            for _ in range(3):
                assert (await post_login("incorrect")).status_code == 401
            assert (await post_login("incorrect")).status_code == 429

            release_pending.set()
            assert (await pending_task).status_code == 401
            now[0] += 61
            assert (await post_login(repository.password)).status_code == 303
        finally:
            release_cancelled.set()
            release_pending.set()
            if cancelled_task is not None and not cancelled_task.done():
                cancelled_task.cancel()
            tasks = [pending_task]
            if cancelled_task is not None:
                tasks.append(cancelled_task)
            await asyncio.gather(*tasks, return_exceptions=True)

    anyio.run(scenario)


@pytest.mark.parametrize("environment", ["test", "prod"])
def test_non_dev_application_rejects_dev_credentials_without_isolated_fixture(environment):
    with pytest.raises(RuntimeError, match="dev configuration"):
        create_app({"environment": environment, "dev_login": True})


def test_health_reports_dependency_outage_without_claiming_readiness(client, repository):
    repository.fail_health = True

    assert client.get("/healthz").status_code == 200
    readiness = client.get("/readyz")
    assert readiness.status_code == 503
    assert readiness.json() == {"status": "unavailable"}


def test_readiness_rejects_false_health_result(client, repository):
    repository.health = lambda: False

    readiness = client.get("/readyz")

    assert readiness.status_code == 503
    assert readiness.json() == {"status": "unavailable"}


def test_readiness_deadline_does_not_block_liveness(repository):
    health_started = threading.Event()
    release_health = threading.Event()

    def stalled_health():
        health_started.set()
        release_health.wait(timeout=4)
        return True

    repository.health = stalled_health
    app = create_app({
        "environment": "test", "testing": True, "health_probes": {}, "readiness_timeout": 0.1,
    }, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client, ThreadPoolExecutor(max_workers=1) as pool:
            readiness_future = pool.submit(client.get, "/readyz")
            assert health_started.wait(timeout=1)
            assert client.get("/healthz").status_code == 200
            readiness = readiness_future.result(timeout=1)
            assert readiness.status_code == 503
    finally:
        release_health.set()


def test_timed_out_readiness_keeps_its_capacity_until_worker_finishes(repository):
    health_started = threading.Event()
    release_health = threading.Event()
    health_finished = threading.Event()
    calls_lock = threading.Lock()
    health_calls = 0

    def stalled_health():
        nonlocal health_calls
        with calls_lock:
            health_calls += 1
        health_started.set()
        if not release_health.wait(timeout=4):
            return False
        else:
            health_finished.set()
        return True

    repository.health = stalled_health
    app = create_app({
        "environment": "test", "testing": True, "health_probes": {},
        "readiness_timeout": 0.05, "readiness_concurrency": 1,
    }, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client:
            first_readiness = client.get("/readyz")
            assert health_started.wait(timeout=1)
            assert first_readiness.status_code == 503

            repeated_readiness = [client.get("/readyz") for _ in range(3)]
            assert [response.status_code for response in repeated_readiness] == [503, 503, 503]
            with calls_lock:
                assert health_calls == 1

            release_health.set()
            assert health_finished.wait(timeout=1)
            recovered_readiness = client.get("/readyz")

        assert recovered_readiness.status_code == 200
        assert recovered_readiness.json() == {"status": "ready"}
    finally:
        release_health.set()


def test_dashboard_shows_unavailable_for_failed_raw_and_catalog_probes(repository):
    app = create_app({
        "environment": "test", "testing": True,
        "health_probes": {"Raw ingest": "http://127.0.0.1:1/healthz", "Katalog": "http://127.0.0.1:1/healthz"},
    }, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        login(client)
        dashboard = client.get("/")

    assert dashboard.status_code == 200
    assert "Raw ingest" in dashboard.text and "Katalog" in dashboard.text
    assert dashboard.text.count("Mavjud emas") == 2


def test_dashboard_probe_deadline_bounds_stalled_service_call(repository):
    probe_started = threading.Event()
    release_probe = threading.Event()

    class StalledProbe(BaseHTTPRequestHandler):
        def do_GET(self):
            probe_started.set()
            release_probe.wait(timeout=4)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    probe_server = ThreadingHTTPServer(("127.0.0.1", 0), StalledProbe)
    probe_thread = threading.Thread(target=probe_server.serve_forever, daemon=True)
    probe_thread.start()
    probe_url = f"http://127.0.0.1:{probe_server.server_port}/healthz"
    app = create_app({
        "environment": "test", "testing": True,
        "health_probes": {"Raw ingest": probe_url, "Katalog": probe_url},
        "health_probe_timeout": 0.1,
    }, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client:
            login(client)
            with ThreadPoolExecutor(max_workers=1) as pool:
                dashboard_future = pool.submit(client.get, "/")
                assert probe_started.wait(timeout=1)
                dashboard = dashboard_future.result(timeout=1)
            assert dashboard.status_code == 200
            assert dashboard.text.count("Mavjud emas") == 2
    finally:
        release_probe.set()
        probe_server.shutdown()
        probe_server.server_close()
        probe_thread.join(timeout=2)


def test_internal_replay_authorization_uses_current_membership_and_source_scope():
    repository = MemoryRepository()
    repository.grants = (
        Grant("OPS", "test", "service", "catalog"),
        Grant("OPS", "test", "source", "source-1"),
    )
    app = create_app({"environment": "test", "testing": True, "internal_token": "synthetic-token"}, repository)
    with TestClient(app, base_url="http://admin.test") as client:
        payload = {"actor": "operator", "environment": "test", "source_id": "source-1"}
        headers = {"Authorization": "Bearer synthetic-token"}
        assert client.post("/internal/catalog/replay-authorize", json=payload, headers=headers).json() == {"allowed": True}
        repository.grants = ()  # authorization is reevaluated after enqueue
        assert client.post("/internal/catalog/replay-authorize", json=payload, headers=headers).json() == {"allowed": False}
        assert client.post("/internal/catalog/replay-authorize", json=payload).status_code == 403


def test_internal_replay_authorization_fails_closed_for_disabled_membership():
    repository = MemoryRepository()
    repository.memberships["operator"].discard("test")
    repository.grants = (Grant("OPS", "test", "global", "*"),)
    app = create_app({"environment": "test", "testing": True, "internal_token": "synthetic-token"}, repository)
    with TestClient(app, base_url="http://admin.test") as client:
        response = client.post("/internal/catalog/replay-authorize",
                               json={"actor": "operator", "environment": "test", "source_id": "source-1"},
                               headers={"Authorization": "Bearer synthetic-token"})
        assert response.json() == {"allowed": False}


def test_release_global_scope_uses_host_allowlist_from_runtime_configuration(monkeypatch):
    repository = MemoryRepository()
    repository.grants = (Grant("RELEASE_APPROVER", "test", "global", "*"),)
    called = {}
    def owner_call(owner, route, payload, principal):
        called.update(owner=owner, route=route, payload=payload, actor=principal.username)
        return {"deployments": [], "snapshot_at": "2026-11-22T00:00:00+00:00"}
    monkeypatch.setenv("RELEASE_ADMIN_SERVICES", "ta-raw-ingest,ta-catalog")
    app = create_app({"environment": "test", "testing": True, "owner_call": owner_call,
                      "health_probes": {}}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        response = client.get("/api/admin/v1/release-status")
    assert response.status_code == 200
    assert called == {"owner": "release", "route": "/admin/status",
                      "payload": {"services": ["ta-catalog", "ta-raw-ingest"]}, "actor": "operator"}


def test_catalog_operations_http_reports_shared_worker_readiness_and_real_dlq_metric():
    from safarhub_admin.owner_api import request_owner

    principal = Operator("ops-test", {}, (Grant("OPS", "test", "service", "catalog"),))
    result = request_owner({}, operation="operations", payload={}, principal=principal, environment="test")
    assert result["metrics"]["service_healthy"] is True
    assert type(result["metrics"]["queue_backlog"]) is int
    assert result["metrics"]["queue_backlog"] >= 0
    assert type(result["metrics"]["dead_letter_queue_backlog"]) is int
    assert result["metrics"]["dead_letter_queue_backlog"] >= 0
    assert "consumer_lag" not in result["metrics"]


def test_scoped_booking_owner_audit_appears_in_audit_api_page_and_csv():
    repository = MemoryRepository()
    repository.grants = (Grant("AUDITOR", "test", "service", "booking"),)
    calls = []

    def owner_call(owner, route, payload, principal):
        calls.append((owner, route, payload, principal.username))
        return {"actions": [{"actor_ref": "+998901234567@example.com", "action": "DISPUTE_OPENED",
                             "target_ref": str(uuid4()), "expected_version": 2, "new_version": 2,
                             "reason_code": "OUTCOME", "occurred_at": "2026-11-22T00:00:00+00:00",
                             "reason": "must-not-be-projected"}]}

    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": owner_call}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        api = client.get("/api/admin/v1/audit")
        page = client.get("/audit")
        csv_export = client.get("/api/admin/v1/audit.csv")
    assert api.status_code == page.status_code == csv_export.status_code == 200
    assert api.json()["events"][0]["action"] == "DISPUTE_OPENED"
    assert api.json()["events"][0]["details"] == {"service": "booking"}
    assert api.json()["events"][0]["actor_ref"].startswith("booking:actor:v1:")
    assert "DISPUTE_OPENED" in page.text and "OUTCOME" in page.text
    assert ("DISPUTE_OPENED" in csv_export.text and "must-not-be-projected" not in csv_export.text
            and "+998901234567@example.com" not in csv_export.text)
    assert "+998901234567@example.com" not in api.text
    assert calls == [("booking", "/admin/booking", {"action": "audit", "limit": 200}, "operator")] * 3


def test_scoped_catalog_replay_audit_appears_in_audit_api_and_csv_without_identity_or_reason():
    source = str(uuid4())
    repository = MemoryRepository()
    repository.grants = (
        Grant("AUDITOR", "test", "service", "catalog"),
        Grant("AUDITOR", "test", "service", "raw"),
        Grant("AUDITOR", "test", "source", source),
    )
    calls = []

    def owner_call(owner, route, payload, principal):
        calls.append((owner, route, payload, principal.username))
        if owner == "raw":
            return {"actions": [{"actor_ref": str(uuid4()), "action": "source_consent_revoke",
                                 "target_ref": str(uuid4()), "reason_code": "CONSENT_REVOKED",
                                 "source_id": source, "prior_revision": 4, "new_revision": 5,
                                 "request_ref": None, "occurred_at": "2026-11-22T00:00:00+00:00",
                                 "reason": "private consent text"}]}
        return {"actions": [{"actor_ref": "+998901234567@example.com", "action": "DLQ_REPLAY",
                             "target_ref": str(uuid4()), "reason_code": "OPERATOR_REQUEST",
                             "outcome": "SUCCEEDED", "source_id": source, "job_id": str(uuid4()),
                             "source_authorization_revision": 7,
                             "error_code": None, "occurred_at": "2026-11-22T00:00:00+00:00",
                             "reason": "private replay reason"}]}

    app = create_app({"environment": "test", "testing": True, "health_probes": {},
                      "owner_call": owner_call}, repository)
    with TestClient(app, base_url="https://admin.test") as client:
        assert login(client).status_code == 303
        api = client.get("/api/admin/v1/audit")
        csv_export = client.get("/api/admin/v1/audit.csv")
    assert api.status_code == csv_export.status_code == 200
    events = api.json()["events"]
    event = next(row for row in events if row["action"] == "DLQ_REPLAY")
    consent_event = next(row for row in events if row["action"] == "source_consent_revoke")
    assert event["details"]["source_id"] == source and event["actor_ref"].startswith("catalog:actor:v1:")
    assert event["prior_version"] == 7
    assert consent_event["details"]["source_id"] == source and consent_event["prior_version"] == 4
    assert "+998901234567@example.com" not in api.text + csv_export.text
    assert "private replay reason" not in api.text + csv_export.text
    assert "private consent text" not in api.text + csv_export.text
    expected = [(owner, "/admin/operations", {"action": "audit", "limit": 200}, "operator")
                for owner in ("catalog", "raw")]
    assert calls == expected * 2


def test_timed_out_health_probe_keeps_its_capacity_until_worker_finishes(repository):
    probe_started = threading.Event()
    release_probe = threading.Event()
    count_lock = threading.Lock()
    requests_seen = []

    class StalledProbe(BaseHTTPRequestHandler):
        def do_GET(self):
            with count_lock:
                requests_seen.append(1)
            probe_started.set()
            release_probe.wait(timeout=4)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    probe_server = ThreadingHTTPServer(("127.0.0.1", 0), StalledProbe)
    probe_thread = threading.Thread(target=probe_server.serve_forever, daemon=True)
    probe_thread.start()
    probe_url = f"http://127.0.0.1:{probe_server.server_port}/healthz"
    app = create_app({
        "environment": "test", "testing": True,
        "health_probes": {"Raw ingest": probe_url, "Katalog": probe_url},
        "health_probe_timeout": 0.1, "health_probe_concurrency": 1,
    }, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client:
            login(client)
            with ThreadPoolExecutor(max_workers=1) as pool:
                first_dashboard = pool.submit(client.get, "/")
                assert probe_started.wait(timeout=1)
                assert first_dashboard.result(timeout=1).status_code == 200
            second_dashboard = client.get("/")
            assert second_dashboard.status_code == 200
            with count_lock:
                assert len(requests_seen) == 1
    finally:
        release_probe.set()
        probe_server.shutdown()
        probe_server.server_close()
        probe_thread.join(timeout=2)


def test_stalled_dashboard_probe_does_not_block_liveness(repository):
    probe_started = threading.Event()
    release_probe = threading.Event()

    class StalledProbe(BaseHTTPRequestHandler):
        def do_GET(self):
            probe_started.set()
            release_probe.wait(timeout=4)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    probe_server = ThreadingHTTPServer(("127.0.0.1", 0), StalledProbe)
    probe_thread = threading.Thread(target=probe_server.serve_forever, daemon=True)
    probe_thread.start()
    probe_url = f"http://127.0.0.1:{probe_server.server_port}/healthz"
    app = create_app({
        "environment": "test", "testing": True,
        "health_probes": {"Raw ingest": probe_url, "Katalog": probe_url},
    }, repository)
    try:
        with TestClient(app, base_url="https://admin.test") as client:
            login(client)
            with ThreadPoolExecutor(max_workers=1) as pool:
                dashboard_future = pool.submit(client.get, "/")
                assert probe_started.wait(timeout=2)
                assert client.get("/healthz").status_code == 200
                release_probe.set()
                assert dashboard_future.result(timeout=2).status_code == 200
    finally:
        release_probe.set()
        probe_server.shutdown()
        probe_server.server_close()
        probe_thread.join(timeout=2)
