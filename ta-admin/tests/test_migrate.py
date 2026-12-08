from __future__ import annotations

import base64
import json
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from authlib.jose import JsonWebKey, jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from safarhub_admin.auth import Operator
from safarhub_admin.app import create_app
from safarhub_admin.database import PostgresRepository, database_url
from safarhub_admin.grants import Grant
from safarhub_admin.migrate import MIGRATION_HEAD, migrate


def test_release_migration_rejects_a_requested_head_the_image_does_not_provide():
    with pytest.raises(RuntimeError, match="requested admin migration head is not present"):
        migrate("999_unavailable")


def test_admin_image_exposes_one_deterministic_migration_head():
    assert MIGRATION_HEAD == "003_driver_review_capability"


def test_migration_preserves_operator_revocation_and_scope():
    dsn = database_url("admin_migrator")
    with psycopg.connect(dsn) as connection:
        previous = connection.execute(
            "SELECT active, scope FROM admin.operators WHERE username = 'operator'",
        ).fetchone()
        connection.execute(
            "UPDATE admin.operators SET active = FALSE, scope = ARRAY[]::text[] WHERE username = 'operator'",
        )

    try:
        migrate()
        with psycopg.connect(dsn) as connection:
            current = connection.execute(
                "SELECT active, scope FROM admin.operators WHERE username = 'operator'",
            ).fetchone()
        assert current == (False, [])
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "UPDATE admin.operators SET active = %s, scope = %s WHERE username = 'operator'",
                (previous[0], previous[1]),
            )


@pytest.mark.parametrize("privilege,statement", [
    ("SELECT", "SELECT id FROM admin.audit_events LIMIT 1"),
    ("UPDATE", "UPDATE admin.audit_events SET action = 'changed'"),
    ("DELETE", "DELETE FROM admin.audit_events"),
    ("TRUNCATE", "TRUNCATE admin.audit_events"),
])
def test_runtime_readiness_rejects_and_migration_revokes_audit_privilege(privilege, statement):
    repository = PostgresRepository(database_url("admin_app"))
    with psycopg.connect(database_url("admin_migrator")) as connection:
        connection.execute(f"GRANT {privilege} ON admin.audit_events TO admin_app")
    try:
        with pytest.raises(RuntimeError, match="privileges are incomplete"):
            repository.health()
    finally:
        migrate()
    assert repository.health() is True
    repository.audit_event("login_failed", "unknown")

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with repository.connect() as connection:
            connection.execute(statement)


@pytest.mark.parametrize("privilege", ["SELECT", "UPDATE"])
def test_runtime_readiness_rejects_column_level_audit_privilege(privilege):
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(f"GRANT {privilege} (action) ON admin.audit_events TO admin_app")
    try:
        with pytest.raises(RuntimeError, match="privileges are incomplete"):
            repository.health()
    finally:
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute(f"REVOKE {privilege} (action) ON admin.audit_events FROM admin_app")


def test_runtime_readiness_fails_when_login_or_session_schema_is_missing():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute("ALTER TABLE admin.sessions RENAME TO sessions_readiness_probe")
    try:
        with pytest.raises(RuntimeError, match="not migrated"):
            repository.health()
    finally:
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute("ALTER TABLE admin.sessions_readiness_probe RENAME TO sessions")


def test_readyz_fails_when_operator_password_column_is_missing():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute("ALTER TABLE admin.operators RENAME COLUMN password_hash TO password_hash_readiness_probe")
    app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    try:
        with TestClient(app) as client:
            assert client.get("/readyz").status_code == 503
    finally:
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute(
                "ALTER TABLE admin.operators RENAME COLUMN password_hash_readiness_probe TO password_hash",
            )


def test_postgres_rotation_is_atomic_and_revokes_the_previous_session():
    app_repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    operator = Operator("operator", {"dashboard": True})
    previous_id = secrets.token_urlsafe(32)
    failed_id = secrets.token_urlsafe(32)
    replacement_id = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    try:
        app_repository.rotate_session(None, operator, previous_id, "csrf-previous", expires_at)
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            app_repository.rotate_session(
                previous_id, Operator("missing-operator", {}), failed_id, "csrf-failed", expires_at,
            )
        assert app_repository.get_session(previous_id, "dev") is not None

        app_repository.rotate_session(previous_id, operator, replacement_id, "csrf-replacement", expires_at)
        assert app_repository.get_session(previous_id, "dev") is None
        assert app_repository.get_session(replacement_id, "dev") is not None
        with psycopg.connect(migrator_dsn) as connection:
            login_events = connection.execute(
                "SELECT count(*) FROM admin.audit_events WHERE action = 'login' AND username = 'operator'",
            ).fetchone()[0]
        assert login_events >= 2
    finally:
        app_repository.revoke_session(previous_id, "operator")
        app_repository.revoke_session(replacement_id, "operator")


def test_oidc_states_are_expiring_and_single_use():
    repository = PostgresRepository(database_url("admin_app"))
    state = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(minutes=1)
    repository.store_oidc_state(state, "fixture-nonce", "fixture-verifier", "fixture-browser", "test", expires)

    assert repository.consume_oidc_state(state, "wrong-browser", "test") is None
    assert repository.consume_oidc_state(state, "fixture-browser", "dev") is None
    assert repository.consume_oidc_state(state, "fixture-browser", "test")["verifier"] == "fixture-verifier"
    assert repository.consume_oidc_state(state, "fixture-browser", "test") is None


def test_scoped_audit_accessor_reads_redacted_events_without_base_table_select():
    repository = PostgresRepository(database_url("admin_app"))
    with psycopg.connect(database_url("admin_migrator")) as connection:
        connection.execute(
            "INSERT INTO admin.audit_events(action,username,environment,details) VALUES (%s,%s,%s,%s)",
            ("access_grant", "unknown", "test", Jsonb({
                "role": "OPS", "scope_type": "source", "scope_ref": "0123456789abcdef",
                "secret": "must-not-leak",
            })),
        )

    events = repository.read_audit(10, "test")
    event = next(event for event in events if event["action"] == "access_grant")
    assert event["username"] == "unknown"
    assert event["details"] == {"role": "OPS", "scope_type": "source", "scope_ref": "0123456789abcdef"}
    assert "must-not-leak" not in str(event)
    assert not any(event["action"] == "access_grant" for event in repository.read_audit(10, "dev"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with repository.connect() as connection:
            connection.execute("SELECT id FROM admin.audit_events LIMIT 1")


def test_migration_does_not_restore_a_revoked_seed_grant():
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(
            "DELETE FROM admin.role_grants WHERE username='operator' AND role='SOURCE_ADMIN' "
            "AND environment='dev' AND scope_type='global' AND scope_id='*'",
        )
    migrate()
    with psycopg.connect(migrator_dsn) as connection:
        count = connection.execute(
            "SELECT count(*) FROM admin.role_grants WHERE username='operator' AND role='SOURCE_ADMIN' "
            "AND environment='dev' AND scope_type='global' AND scope_id='*'",
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES ('operator','SOURCE_ADMIN','dev','global','*','test-restore') ON CONFLICT DO NOTHING",
        )
    assert count == 0


def test_driver_review_capability_is_seeded_once_and_not_restored_after_revoke():
    migrator_dsn = database_url("admin_migrator")
    grant = ("operator", "BOOKING_SUPPORT", "dev", "service", "booking.driver_review")
    with psycopg.connect(migrator_dsn) as connection:
        initial = connection.execute("SELECT count(*) FROM admin.role_grants WHERE username=%s AND role=%s "
                                     "AND environment=%s AND scope_type=%s AND scope_id=%s", grant).fetchone()[0]
    assert initial in (0, 1)
    if initial:
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute("DELETE FROM admin.role_grants WHERE username=%s AND role=%s AND environment=%s "
                               "AND scope_type=%s AND scope_id=%s", grant)
    migrate()
    with psycopg.connect(migrator_dsn) as connection:
        assert connection.execute("SELECT count(*) FROM admin.role_grants WHERE username=%s AND role=%s "
                                  "AND environment=%s AND scope_type=%s AND scope_id=%s", grant).fetchone()[0] == 0


def test_role_grant_mutation_is_versioned_idempotent_and_revocation_is_immediate():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute("DELETE FROM admin.role_grants WHERE username='grant-target'")
        connection.execute(
            "INSERT INTO admin.operators(username,password_hash,scope) VALUES ('grant-target','unused',ARRAY[]::text[]) "
            "ON CONFLICT (username) DO UPDATE SET active=TRUE, version=1",
        )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) "
            "VALUES ('grant-target','test','test') ON CONFLICT DO NOTHING",
        )
        connection.execute(
            "INSERT INTO admin.operators(username,password_hash,scope) VALUES ('operator','unused',ARRAY[]::text[]) "
            "ON CONFLICT (username) DO UPDATE SET active=TRUE",
        )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) "
            "VALUES ('operator','test','test') ON CONFLICT DO NOTHING",
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES ('operator','ACCESS_ADMIN','test','global','*','test') ON CONFLICT DO NOTHING",
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES ('grant-target','ACCESS_ADMIN','test','global','*','test') ON CONFLICT DO NOTHING",
        )

    target_session = secrets.token_urlsafe(32)
    repository.rotate_session(None, Operator("grant-target", {}), target_session, "csrf", datetime.now(timezone.utc) + timedelta(hours=1), "test")
    target_app = create_app({"environment": "test", "testing": True, "health_probes": {}}, repository)
    with TestClient(target_app) as client:
        client.cookies.set("admin_session", target_session)
        assert client.get("/api/admin/v1/access").status_code == 200

    manager_grants = (Grant("ACCESS_ADMIN", "test", "global", "*"),)
    idempotency_key = f"revoke-target-admin-{secrets.token_urlsafe(8)}"
    request_digest = repository.digest(idempotency_key)
    result = repository.mutate_access(
        actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
        expected_version=1, action="revoke", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
        idempotency_key=idempotency_key, request_digest=request_digest, reason_code="access_review",
    )
    assert repository.mutate_access(
        actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
        expected_version=1, action="revoke", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
        idempotency_key=idempotency_key, request_digest=request_digest, reason_code="access_review",
    ) == result
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(
            "DELETE FROM admin.role_grants WHERE username='operator' AND role='ACCESS_ADMIN' AND environment='test'",
        )
    with pytest.raises(PermissionError):
        repository.mutate_access(
            actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
            expected_version=1, action="revoke", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
            idempotency_key=idempotency_key, request_digest=request_digest, reason_code="access_review",
        )
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES ('operator','ACCESS_ADMIN','test','global','*','test') ON CONFLICT DO NOTHING",
        )
    with pytest.raises(ValueError, match="version_conflict"):
        repository.mutate_access(
            actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
            expected_version=1, action="grant", grant=Grant("REVIEWER", "test", "source", "source-1"),
            idempotency_key=f"stale-version-{secrets.token_urlsafe(8)}", request_digest=repository.digest("stale"), reason_code="scope_update",
        )
    with pytest.raises(PermissionError):
        repository.mutate_access(
            actor="operator", actor_grants=manager_grants, environment="test", username="operator",
            expected_version=1, action="grant", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
            idempotency_key=f"self-escalation-{secrets.token_urlsafe(8)}", request_digest=repository.digest("self"), reason_code="scope_update",
        )
    with pytest.raises(PermissionError):
        repository.mutate_access(
            actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
            expected_version=2, action="grant", grant=Grant("OPS", "prod", "global", "*"),
            idempotency_key=f"cross-env-{secrets.token_urlsafe(8)}", request_digest=repository.digest("cross-env"), reason_code="scope_update",
        )
    with TestClient(target_app) as client:
        client.cookies.set("admin_session", target_session)
        assert client.get("/api/admin/v1/access").status_code == 401
    repository.mutate_access(
        actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
        expected_version=2, action="grant", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
        idempotency_key=f"restore-admin-{secrets.token_urlsafe(8)}", request_digest=repository.digest("restore"), reason_code="scope_update",
    )
    replacement_session = secrets.token_urlsafe(32)
    repository.rotate_session(None, Operator("grant-target", {}), replacement_session, "new-csrf", datetime.now(timezone.utc) + timedelta(hours=1), "test")
    with TestClient(target_app) as client:
        client.cookies.set("admin_session", target_session)
        assert client.get("/api/admin/v1/access").status_code == 401
        client.cookies.set("admin_session", replacement_session)
        assert client.get("/api/admin/v1/access").status_code == 200
    before_disable = secrets.token_urlsafe(32)
    repository.rotate_session(None, Operator("grant-target", {}), before_disable, "disable-csrf", datetime.now(timezone.utc) + timedelta(hours=1), "test")
    with TestClient(target_app) as client:
        client.cookies.set("admin_session", before_disable)
        assert client.get("/api/admin/v1/me").status_code == 200
    repository.mutate_access(
        actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
        expected_version=3, action="disable", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
        idempotency_key=f"disable-target-{secrets.token_urlsafe(8)}", request_digest=repository.digest("disable"), reason_code="offboard",
    )
    with TestClient(target_app) as client:
        client.cookies.set("admin_session", before_disable)
        assert client.get("/api/admin/v1/me").status_code == 401
    assert repository.get_session(before_disable, "test") is None
    with psycopg.connect(migrator_dsn) as connection:
        assert connection.execute("SELECT active FROM admin.operators WHERE username='grant-target'").fetchone()[0] is True
        membership = connection.execute(
            "SELECT active,version FROM admin.operator_environments WHERE username='grant-target' AND environment='test'",
        ).fetchone()
        assert membership == (False, 4)
        assert connection.execute("SELECT count(*) FROM admin.role_grants WHERE username='grant-target' AND environment='test'").fetchone()[0] == 1
    with pytest.raises(ValueError, match="membership_disabled"):
        repository.mutate_access(
            actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
            expected_version=4, action="grant", grant=Grant("OPS", "test", "global", "*"),
            idempotency_key=f"grant-while-disabled-{secrets.token_urlsafe(8)}",
            request_digest=repository.digest("grant-disabled"), reason_code="scope_update",
        )
    repository.mutate_access(
        actor="operator", actor_grants=manager_grants, environment="test", username="grant-target",
        expected_version=4, action="enable", grant=Grant("ACCESS_ADMIN", "test", "global", "*"),
        idempotency_key=f"explicit-enable-{secrets.token_urlsafe(8)}",
        request_digest=repository.digest("enable"), reason_code="access_review",
    )
    assert repository.get_session(before_disable, "test") is None
    with psycopg.connect(migrator_dsn) as connection:
        assert connection.execute(
            "SELECT active,version FROM admin.operator_environments WHERE username='grant-target' AND environment='test'",
        ).fetchone() == (True, 5)
    repository.revoke_session(target_session, "grant-target", "test")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute("DELETE FROM admin.operators WHERE username='grant-target'")


def test_identity_binding_is_immutable_and_environment_bound():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(
            "INSERT INTO admin.operators(username,password_hash,scope,issuer,subject) "
            "VALUES ('oidc-fixture','unused',ARRAY[]::text[],'https://issuer.test','immutable-sub')",
        )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) "
            "VALUES ('oidc-fixture','test','fixture')",
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES ('oidc-fixture','REVIEWER','test','source','source-1','fixture')",
        )
    try:
        assert repository.get_oidc_operator("https://issuer.test", "immutable-sub", "test") is not None
        assert repository.get_oidc_operator("https://issuer.test", "immutable-sub", "prod") is None
        with pytest.raises(psycopg.errors.RaiseException, match="identity is immutable"):
            with psycopg.connect(migrator_dsn) as connection:
                connection.execute(
                    "UPDATE admin.operators SET subject='replacement-sub' WHERE username='oidc-fixture'",
                )
    finally:
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute("DELETE FROM admin.operators WHERE username='oidc-fixture'")


def test_local_oidc_callback_uses_preprovisioned_membership_and_authenticates_operator(tmp_path):
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    signing_key = JsonWebKey.import_key(pem, {"kid": "integration-key", "use": "sig"})
    numbers = private.public_key().public_numbers()
    to_b64 = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode()
    public_jwk = {
        "kty": "RSA", "kid": "integration-key", "use": "sig", "alg": "RS256",
        "n": to_b64(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": to_b64(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }
    box = {"nonce": ""}

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send_json(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/.well-known/openid-configuration":
                self.send_json({
                    "issuer": issuer, "authorization_endpoint": issuer + "/authorize",
                    "token_endpoint": issuer + "/token", "jwks_uri": issuer + "/jwks",
                    "token_endpoint_auth_methods_supported": ["client_secret_post"],
                })
            elif self.path == "/jwks":
                self.send_json({"keys": [public_jwk]})
            else:
                self.send_error(404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
            fields = parse_qs(body)
            assert fields["client_id"] == ["admin-integration-client"]
            assert fields["client_secret"] == ["synthetic-local-secret"]
            now = int(datetime.now(timezone.utc).timestamp())
            claims = {
                "iss": issuer, "sub": "integration-subject", "aud": "admin-integration-client",
                "iat": now, "exp": now + 300, "nonce": box["nonce"],
                "acr": "urn:example:mfa", "auth_time": now,
            }
            token = jwt.encode({"alg": "RS256", "kid": "integration-key"}, claims, signing_key).decode()
            self.send_json({"id_token": token, "access_token": "synthetic-access-token"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    issuer = f"http://127.0.0.1:{server.server_port}"
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    secret_file = tmp_path / "synthetic-client-secret"
    secret_file.write_text("synthetic-local-secret")
    username = "oidc-app-fixture"
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(
            "INSERT INTO admin.operators(username,password_hash,scope,issuer,subject) "
            "VALUES (%s,'disabled',ARRAY[]::text[],%s,'integration-subject')",
            (username, issuer),
        )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) VALUES (%s,'test','fixture')",
            (username,),
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES (%s,'REVIEWER','test','global','*','fixture')", (username,),
        )
    try:
        app = create_app({
            "environment": "test", "testing": True, "health_probes": {},
            "oidc": {
                "issuer": issuer, "client_id": "admin-integration-client",
                "client_secret_file": str(secret_file),
                "redirect_uri": "https://admin.test/auth/oidc/callback",
                "accepted_acr": {"urn:example:mfa"}, "allow_http_test": True,
            },
        }, repository)
        with TestClient(app, base_url="https://admin.test") as client:
            start = client.get("/auth/oidc/login", follow_redirects=False)
            assert start.status_code == 303
            query = parse_qs(urlsplit(start.headers["location"]).query)
            box["nonce"] = query["nonce"][0]
            callback = client.get(
                "/auth/oidc/callback", params={"state": query["state"][0], "code": "synthetic-code"},
                follow_redirects=False,
            )
            assert callback.status_code == 303
            assert "admin_session=" in callback.headers["set-cookie"]
            me = client.get("/api/admin/v1/me")
            assert me.status_code == 200
            assert me.json()["username"] == username
            assert [grant["role"] for grant in me.json()["grants"]] == ["REVIEWER"]
            assert client.get("/").status_code == 200
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute("DELETE FROM admin.operators WHERE username=%s", (username,))


def test_operator_membership_and_session_are_bound_to_one_environment():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    with psycopg.connect(migrator_dsn) as connection:
        connection.execute(
            "INSERT INTO admin.operators(username,password_hash,scope,issuer,subject) "
            "VALUES ('env-fixture','unused',ARRAY[]::text[],'https://issuer.test','env-sub')",
        )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) VALUES "
            "('env-fixture','test','fixture'),('env-fixture','prod','fixture')",
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
            "VALUES ('env-fixture','REVIEWER','test','source','src-1','fixture')",
        )
    session_id = secrets.token_urlsafe(32)
    try:
        test_operator = repository.get_oidc_operator("https://issuer.test", "env-sub", "test")
        prod_operator = repository.get_oidc_operator("https://issuer.test", "env-sub", "prod")
        assert test_operator and [g.environment for g in test_operator.grants] == ["test"]
        assert prod_operator and prod_operator.grants == ()
        repository.rotate_session(None, test_operator, session_id, "csrf", datetime.now(timezone.utc) + timedelta(hours=1), "test")
        assert repository.get_session(session_id, "test") is not None
        assert repository.get_session(session_id, "prod") is None
    finally:
        repository.revoke_session(session_id, "env-fixture", "test")
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute("DELETE FROM admin.operators WHERE username='env-fixture'")


def test_scoped_operator_list_hides_other_scopes_and_unassigned_environments():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    users = ["list-manager-fixture", "list-source-fixture", "list-other-fixture", "list-empty-fixture"]
    with psycopg.connect(migrator_dsn) as connection:
        for username in users:
            connection.execute(
                "INSERT INTO admin.operators(username,password_hash,scope) VALUES (%s,'unused',ARRAY[]::text[])",
                (username,),
            )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) "
            "SELECT username,'test','fixture' FROM admin.operators WHERE username = ANY(%s)", (users,),
        )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) "
            "VALUES ('list-other-fixture','prod','fixture')",
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) VALUES "
            "('list-manager-fixture','ACCESS_ADMIN','test','source','src-1','fixture'),"
            "('list-source-fixture','REVIEWER','test','source','src-1','fixture'),"
            "('list-source-fixture','OPS','test','global','*','fixture'),"
            "('list-other-fixture','REVIEWER','test','source','src-2','fixture')",
        )
    try:
        visible = repository.list_operators("test", "list-manager-fixture")
        assert [row["username"] for row in visible] == ["list-source-fixture"]
        manager = (Grant("ACCESS_ADMIN", "test", "source", "src-1"),)
        for action in ("disable", "enable"):
            with pytest.raises(PermissionError):
                repository.mutate_access(
                    actor="list-manager-fixture", actor_grants=manager, environment="test",
                    username="list-source-fixture", expected_version=1, action=action,
                    grant=Grant("ACCESS_ADMIN", "test", "source", "src-1"),
                    idempotency_key=f"narrow-lifecycle-{action}",
                    request_digest=repository.digest(f"lifecycle-{action}"), reason_code="scope_update",
                )
        with psycopg.connect(migrator_dsn) as connection:
            assert connection.execute(
                "SELECT active FROM admin.operator_environments WHERE username='list-source-fixture' AND environment='test'",
            ).fetchone()[0] is True
            assert connection.execute(
                "SELECT count(*) FROM admin.role_grants WHERE username='list-source-fixture' AND environment='test'",
            ).fetchone()[0] == 2
        with pytest.raises(PermissionError):
            repository.mutate_access(
                actor="list-manager-fixture", actor_grants=manager, environment="test",
                username="list-other-fixture", expected_version=1, action="grant",
                grant=Grant("REVIEWER", "test", "source", "src-1"),
                idempotency_key="guessed-existing-target", request_digest=repository.digest("guessed"),
                reason_code="scope_update",
            )
        with pytest.raises(PermissionError):
            repository.mutate_access(
                actor="list-manager-fixture", actor_grants=manager, environment="test",
                username="list-empty-fixture", expected_version=1, action="grant",
                grant=Grant("REVIEWER", "test", "source", "src-1"),
                idempotency_key="guessed-empty-target", request_digest=repository.digest("empty"),
                reason_code="scope_update",
            )
    finally:
        with psycopg.connect(migrator_dsn) as connection:
            for username in users:
                connection.execute("DELETE FROM admin.operators WHERE username=%s", (username,))


def test_mutations_require_exact_environment_membership_and_idempotency_is_environment_local():
    repository = PostgresRepository(database_url("admin_app"))
    migrator_dsn = database_url("admin_migrator")
    users = ("membership-only-prod", "membership-both-envs")
    with psycopg.connect(migrator_dsn) as connection:
        for username in users:
            connection.execute(
                "INSERT INTO admin.operators(username,password_hash,scope) VALUES (%s,'unused',ARRAY[]::text[])",
                (username,),
            )
        connection.execute(
            "INSERT INTO admin.operator_environments(username,environment,provisioned_by) VALUES "
            "('membership-only-prod','prod','fixture'),"
            "('membership-both-envs','test','fixture'),('membership-both-envs','prod','fixture'),"
            "('operator','test','fixture'),('operator','prod','fixture') ON CONFLICT DO NOTHING",
        )
        connection.execute(
            "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) VALUES "
            "('operator','ACCESS_ADMIN','test','global','*','fixture'),"
            "('operator','ACCESS_ADMIN','prod','global','*','fixture') ON CONFLICT DO NOTHING",
        )
    global_admin = (Grant("ACCESS_ADMIN", "test", "global", "*"), Grant("ACCESS_ADMIN", "prod", "global", "*"))
    same_key = f"environment-local-{secrets.token_urlsafe(8)}"
    try:
        with pytest.raises(LookupError, match="operator_not_found"):
            repository.mutate_access(
                actor="operator", actor_grants=global_admin, environment="test", username=users[0],
                expected_version=1, action="grant", grant=Grant("OPS", "test", "global", "*"),
                idempotency_key="membership-required", request_digest=repository.digest("test-first"),
                reason_code="scope_update", request_id="membership-test",
            )
        for environment in ("test", "prod"):
            repository.mutate_access(
                actor="operator", actor_grants=global_admin, environment=environment,
                username=users[1], expected_version=1, action="grant",
                grant=Grant("OPS", environment, "global", "*"), idempotency_key=same_key,
                request_digest=repository.digest(environment), reason_code="scope_update",
                request_id=f"request-{environment}",
            )
        with psycopg.connect(migrator_dsn) as connection:
            rows = connection.execute(
                "SELECT environment FROM admin.mutation_keys WHERE actor='operator' AND idempotency_key=%s ORDER BY environment",
                (same_key,),
            ).fetchall()
            assert rows == [("prod",), ("test",)]
            assert connection.execute(
                "SELECT count(*) FROM admin.operator_environments WHERE username=%s AND environment='test'",
                (users[0],),
            ).fetchone()[0] == 0
            connection.execute(
                "DELETE FROM admin.operator_environments WHERE username=%s AND environment='test'",
                (users[1],),
            )
        with pytest.raises(LookupError, match="operator_not_found"):
            repository.mutate_access(
                actor="operator", actor_grants=global_admin, environment="test",
                username=users[1], expected_version=1, action="grant",
                grant=Grant("OPS", "test", "global", "*"), idempotency_key=same_key,
                request_digest=repository.digest("test"), reason_code="scope_update",
                request_id="request-replay",
            )
    finally:
        with psycopg.connect(migrator_dsn) as connection:
            connection.execute("DELETE FROM admin.mutation_keys WHERE actor='operator' AND idempotency_key=%s", (same_key,))
            for username in users:
                connection.execute("DELETE FROM admin.operators WHERE username=%s", (username,))
            connection.execute("DELETE FROM admin.role_grants WHERE username='operator' AND environment='prod' AND role='ACCESS_ADMIN'")
            connection.execute("DELETE FROM admin.operator_environments WHERE username='operator' AND environment='prod'")
