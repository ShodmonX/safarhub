from __future__ import annotations

import hashlib
import re
import os
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .auth import Operator, Session, password_hash, password_matches
from .grants import Grant, can_assign


def read_secret(name: str) -> str:
    path = Path(os.environ.get("SAFARHUB_SECRET_DIR", "/run/secrets")) / name
    return path.read_text().strip()


def database_url(role: str) -> str:
    host = os.environ.get("ADMIN_DB_HOST", "postgres")
    return psycopg.conninfo.make_conninfo(
        host=host, dbname="safarhub", user=role, password=read_secret(role),
        connect_timeout=3, options="-c statement_timeout=3000 -c lock_timeout=1000",
        application_name="safarhub-admin",
    )


class PostgresRepository:
    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or database_url("admin_app")

    def connect(self):
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def check_password(self, username: str, password: str, environment: str | None = None) -> Operator | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT username, password_hash, active, scope FROM admin.operators WHERE username = %s",
                (username,),
            ).fetchone()
        if not row or not row["active"] or not password_matches(password, row["password_hash"]):
            return None
        return self.get_operator(row["username"], environment)

    def rotate_session(
        self, prior_session_id: str | None, operator: Operator, session_id: str,
        csrf_token: str, expires_at: datetime, environment: str = "dev",
    ) -> Session:
        with self.connect() as connection:
            if prior_session_id:
                connection.execute(
                    "DELETE FROM admin.sessions WHERE session_digest = %s AND environment=%s",
                    (self.digest(prior_session_id), environment),
                )
            connection.execute(
                "INSERT INTO admin.sessions (session_digest, username, csrf_token, expires_at, environment) "
                "VALUES (%s, %s, %s, %s, %s)",
                (self.digest(session_id), operator.username, csrf_token, expires_at, environment),
            )
            self._insert_audit(connection, "login", operator.username, environment)
        return Session(session_id, operator.username, csrf_token, expires_at)

    def get_session(self, session_id: str, environment: str = "dev") -> Session | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT username, csrf_token, expires_at FROM admin.sessions "
                "WHERE session_digest = %s AND environment = %s AND expires_at > %s",
                (self.digest(session_id), environment, datetime.now(timezone.utc)),
            ).fetchone()
        if not row:
            return None
        return Session(session_id, row["username"], row["csrf_token"], row["expires_at"])

    def get_operator(self, username: str, environment: str | None = None) -> Operator | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT username, active, scope, version, issuer, subject FROM admin.operators WHERE username = %s",
                (username,),
            ).fetchone()
            assigned = None
            if row and environment:
                assigned = connection.execute(
                    "SELECT version FROM admin.operator_environments WHERE username=%s AND environment=%s AND active",
                    (username, environment),
                ).fetchone()
            grants = []
            if row:
                query = "SELECT role, environment, scope_type, scope_id FROM admin.role_grants WHERE username = %s"
                params = (username,)
                if environment:
                    query += " AND environment = %s"
                    params += (environment,)
                grants = connection.execute(query, params).fetchall()
        if not row or not row["active"] or (environment and not assigned):
            return None
        return Operator(
            row["username"], {name: True for name in row["scope"]},
            tuple(Grant(**item) for item in grants), assigned["version"] if environment else row["version"],
            row["issuer"], row["subject"],
        )

    def get_oidc_operator(self, issuer: str, subject: str, environment: str) -> Operator | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT username FROM admin.operators WHERE issuer = %s AND subject = %s AND active",
                (issuer, subject),
            ).fetchone()
        return self.get_operator(row["username"], environment) if row else None

    def store_oidc_state(self, state: str, nonce: str, verifier: str, browser_binding: str,
                         environment: str, expires_at: datetime) -> None:
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM admin.oidc_states WHERE expires_at <= %s", (datetime.now(timezone.utc),),
            )
            connection.execute(
                "INSERT INTO admin.oidc_states (state_digest, browser_digest, nonce, verifier, environment, expires_at) VALUES (%s,%s,%s,%s,%s,%s)",
                (self.digest(state), self.digest(browser_binding), nonce, verifier, environment, expires_at),
            )

    def consume_oidc_state(self, state: str, browser_binding: str, environment: str) -> dict | None:
        with self.connect() as connection:
            row = connection.execute(
                "DELETE FROM admin.oidc_states WHERE state_digest = %s AND browser_digest = %s AND environment = %s AND expires_at > %s "
                "RETURNING nonce, verifier, environment, expires_at",
                (self.digest(state), self.digest(browser_binding), environment, datetime.now(timezone.utc)),
            ).fetchone()
        return dict(row) if row else None

    def list_operators(self, environment: str, actor: str) -> list[dict]:
        with self.connect() as connection:
            actor_row = connection.execute(
                "SELECT active FROM admin.operators WHERE username=%s", (actor,),
            ).fetchone()
            if not actor_row or not actor_row["active"] or not connection.execute(
                "SELECT 1 FROM admin.operator_environments WHERE username=%s AND environment=%s AND active", (actor, environment),
            ).fetchone():
                raise PermissionError("actor_not_in_environment")
            grants = connection.execute(
                "SELECT role, environment, scope_type, scope_id FROM admin.role_grants WHERE username=%s AND environment=%s",
                (actor, environment),
            ).fetchall()
            actor_grants = tuple(Grant(**g) for g in grants if g["role"] == "ACCESS_ADMIN")
            if not actor_grants:
                raise PermissionError("access_admin_required")
            if any(g.scope_type == "global" for g in actor_grants):
                rows = connection.execute(
                    "SELECT o.username, (o.active AND e.active) AS active, e.version FROM admin.operators o "
                    "JOIN admin.operator_environments e USING (username) WHERE e.environment=%s AND o.username<>%s ORDER BY o.username",
                    (environment, actor),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT DISTINCT o.username, (o.active AND e.active) AS active, e.version FROM admin.operators o "
                    "JOIN admin.operator_environments e USING (username) "
                    "JOIN admin.role_grants g USING (username) WHERE e.environment=%s AND g.environment=%s "
                    "AND o.username<>%s "
                    "AND (g.scope_type,g.scope_id) IN (SELECT scope_type,scope_id FROM admin.role_grants "
                    "WHERE username=%s AND environment=%s AND role='ACCESS_ADMIN' AND scope_type<>'global') "
                    "ORDER BY o.username", (environment, environment, actor, actor, environment),
                ).fetchall()
            grants = connection.execute(
                "SELECT username, role, environment, scope_type, scope_id FROM admin.role_grants "
                "WHERE environment = %s ORDER BY username, role, scope_type, scope_id", (environment,),
            ).fetchall()
            if not any(g.scope_type == "global" for g in actor_grants):
                allowed_scopes = {(g.scope_type, g.scope_id) for g in actor_grants}
                grants = [g for g in grants if (g["scope_type"], g["scope_id"]) in allowed_scopes]
        by_user: dict[str, list[dict]] = {}
        for grant in grants:
            by_user.setdefault(grant["username"], []).append({k: grant[k] for k in ("role", "environment", "scope_type", "scope_id")})
        return [{"username": r["username"], "active": r["active"], "version": r["version"], "grants": by_user.get(r["username"], [])} for r in rows]

    def read_audit(self, limit: int = 100, environment: str = "dev") -> list[dict]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT id, action, username, subject_ref, actor_ref, request_ref, reason_code, prior_version, new_version, outcome, details, occurred_at FROM admin.read_audit_events(%s, %s)",
                (limit, environment),
            ).fetchall()
        return [
            {**dict(row), "occurred_at": row["occurred_at"].isoformat()}
            for row in rows
        ]

    def mutate_access(self, *, actor: str, actor_grants: tuple[Grant, ...], environment: str,
                      username: str, expected_version: int, action: str, grant: Grant | None,
                      idempotency_key: str, request_digest: bytes, reason_code: str,
                      request_id: str = "internal") -> dict:
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", reason_code):
            raise ValueError("invalid_reason_code")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id):
            raise ValueError("invalid_request_id")
        with self.connect() as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"admin-access:{actor}:{environment}:{idempotency_key}",),
            )
            actor_row = connection.execute(
                "SELECT active FROM admin.operators WHERE username=%s FOR UPDATE", (actor,),
            ).fetchone()
            actor_environment = connection.execute(
                "SELECT 1 FROM admin.operator_environments WHERE username=%s AND environment=%s AND active FOR UPDATE",
                (actor, environment),
            ).fetchone()
            if not actor_row or not actor_row["active"] or not actor_environment:
                raise PermissionError("actor_inactive")
            current_grants = tuple(Grant(**r) for r in connection.execute(
                "SELECT role, environment, scope_type, scope_id FROM admin.role_grants WHERE username=%s AND environment=%s",
                (actor, environment),
            ).fetchall())
            if action in {"disable", "enable"}:
                if not any(
                    g.role == "ACCESS_ADMIN" and g.environment == environment
                    and g.scope_type == "global" and g.scope_id == "*" for g in current_grants
                ):
                    raise PermissionError("global_access_admin_required")
                grant = Grant("ACCESS_ADMIN", environment, "global", "*")
            elif action not in {"grant", "revoke"} or not grant:
                raise ValueError("invalid_mutation")
            if grant.environment != environment:
                raise PermissionError("environment_mismatch")
            if username == actor or not can_assign(current_grants, environment, username, actor, grant):
                raise PermissionError("scope_not_assignable")

            target = connection.execute(
                "SELECT o.active AS operator_active, e.active AS membership_active, e.version "
                "FROM admin.operators o JOIN admin.operator_environments e USING (username) "
                "WHERE o.username=%s AND e.environment=%s FOR UPDATE OF o,e",
                (username, environment),
            ).fetchone()
            if not target:
                raise LookupError("operator_not_found")
            if not target["operator_active"]:
                raise LookupError("operator_not_found")
            scoped = not any(g.scope_type == "global" for g in current_grants if g.role == "ACCESS_ADMIN")
            if scoped:
                visible_target = connection.execute(
                    "SELECT 1 FROM admin.role_grants WHERE username=%s AND environment=%s AND (scope_type,scope_id) IN "
                    "(SELECT scope_type,scope_id FROM admin.role_grants WHERE username=%s AND environment=%s "
                    "AND role='ACCESS_ADMIN' AND scope_type<>'global') LIMIT 1",
                    (username, environment, actor, environment),
                ).fetchone()
                if not visible_target:
                    raise PermissionError("target_out_of_scope")
            prior = connection.execute(
                "SELECT request_digest, response FROM admin.mutation_keys "
                "WHERE actor=%s AND environment=%s AND idempotency_key=%s",
                (actor, environment, idempotency_key),
            ).fetchone()
            if prior:
                if prior["request_digest"] != request_digest:
                    raise ValueError("idempotency_conflict")
                return prior["response"]
            if target["version"] != expected_version:
                raise ValueError("version_conflict")
            old_version = target["version"]
            if action == "grant":
                if not target["membership_active"]:
                    raise ValueError("membership_disabled")
                inserted = connection.execute(
                    "INSERT INTO admin.role_grants(username,role,environment,scope_type,scope_id,granted_by) "
                    "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (username, grant.role, grant.environment, grant.scope_type, grant.scope_id, actor),
                )
                if inserted.rowcount == 0:
                    raise ValueError("grant_already_exists")
            elif action == "revoke":
                deleted = connection.execute(
                    "DELETE FROM admin.role_grants WHERE username=%s AND role=%s AND environment=%s AND scope_type=%s AND scope_id=%s",
                    (username, grant.role, grant.environment, grant.scope_type, grant.scope_id),
                )
                if deleted.rowcount == 0:
                    raise LookupError("grant_not_found")
            else:
                enabled = action == "enable"
                if target["membership_active"] == enabled:
                    raise ValueError("membership_already_enabled" if enabled else "membership_already_disabled")
                connection.execute(
                    "UPDATE admin.operator_environments SET active=%s WHERE username=%s AND environment=%s",
                    (enabled, username, environment),
                )
            connection.execute(
                "DELETE FROM admin.sessions WHERE username=%s AND environment=%s",
                (username, environment),
            )
            new_version = old_version + 1
            connection.execute(
                "UPDATE admin.operator_environments SET version=%s WHERE username=%s AND environment=%s",
                (new_version, username, environment),
            )
            result = {"username": username, "version": new_version, "action": action}
            connection.execute(
                "INSERT INTO admin.mutation_keys(actor,environment,idempotency_key,request_digest,response) VALUES (%s,%s,%s,%s,%s)",
                (actor, environment, idempotency_key, request_digest, Jsonb(result)),
            )
            audit_details = {}
            if grant:
                audit_details = {
                    "role": grant.role, "scope_type": grant.scope_type,
                    "scope_ref": hashlib.sha256(grant.scope_id.encode()).hexdigest()[:16],
                }
            self._insert_audit(
                connection, f"access_{action}", actor, environment, username,
                {**audit_details, "reason_code": reason_code},
                reason_code=reason_code, prior_version=old_version, new_version=new_version,
                actor_ref=self._safe_ref(actor), request_ref=self._safe_ref(request_id), outcome="success",
            )
        return result

    def revoke_session(self, session_id: str, username: str, environment: str = "dev") -> None:
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM admin.sessions WHERE session_digest = %s AND environment=%s",
                (self.digest(session_id), environment),
            )
            self._insert_audit(connection, "logout", username, environment)

    def audit_event(self, action: str, username: str, environment: str = "dev") -> None:
        with self.connect() as connection:
            self._insert_audit(connection, action, username, environment)

    @staticmethod
    def _insert_audit(connection, action: str, username: str, environment: str = "dev",
                       subject: str | None = None, details: dict | None = None, *,
                       reason_code: str | None = None, prior_version: int | None = None,
                       new_version: int | None = None, actor_ref: str | None = None,
                       request_ref: str | None = None, outcome: str = "success") -> None:
        safe_username = "operator" if username == "operator" else "unknown"
        subject_ref = PostgresRepository._safe_ref(subject) if subject else None
        connection.execute(
            "INSERT INTO admin.audit_events (action, username, environment, subject_ref, details, actor_ref, request_ref, "
            "reason_code, prior_version, new_version, outcome) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (action[:40], safe_username, environment, subject_ref, Jsonb(details or {}), actor_ref, request_ref,
             reason_code, prior_version, new_version, outcome),
        )

    @staticmethod
    def _safe_ref(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()[:20]

    def health(self) -> bool:
        with self.connect() as connection:
            tables = connection.execute(
                "SELECT to_regclass('admin.operators') AS operators, "
                "to_regclass('admin.sessions') AS sessions, "
                "to_regclass('admin.audit_events') AS audit_events, "
                "to_regclass('admin.role_grants') AS role_grants, "
                "to_regclass('admin.operator_environments') AS operator_environments, "
                "to_regclass('admin.oidc_states') AS oidc_states, "
                "to_regclass('admin.mutation_keys') AS mutation_keys",
            ).fetchone()
            if not all(tables.values()):
                raise RuntimeError("admin schema is not migrated")
            column_rows = connection.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'admin' AND table_name IN ('operators', 'sessions', 'audit_events', 'role_grants', 'operator_environments', 'oidc_states', 'mutation_keys')",
            ).fetchall()
            columns = {}
            for row in column_rows:
                columns.setdefault(row["table_name"], set()).add(row["column_name"])
            expected_columns = {
                "operators": {"username", "password_hash", "active", "scope", "version", "issuer", "subject"},
                "sessions": {"session_digest", "username", "csrf_token", "expires_at", "environment"},
                "audit_events": {"id", "action", "username", "occurred_at", "environment", "subject_ref", "details", "actor_ref", "request_ref", "reason_code", "prior_version", "new_version", "outcome"},
                "role_grants": {"username", "role", "environment", "scope_type", "scope_id", "granted_by"},
                "operator_environments": {"username", "environment", "provisioned_by", "active", "version"},
                "oidc_states": {"state_digest", "browser_digest", "nonce", "verifier", "environment", "expires_at"},
                "mutation_keys": {"actor", "environment", "idempotency_key", "request_digest", "response"},
            }
            if any(not required.issubset(columns.get(table, set())) for table, required in expected_columns.items()):
                raise RuntimeError("admin schema shape is incomplete")
            privileges = connection.execute(
                "SELECT has_table_privilege(current_user, 'admin.operators', 'SELECT') "
                "AND has_table_privilege(current_user, 'admin.sessions', 'SELECT') "
                "AND has_table_privilege(current_user, 'admin.sessions', 'INSERT') "
                "AND has_table_privilege(current_user, 'admin.sessions', 'DELETE') "
                "AND has_table_privilege(current_user, 'admin.operator_environments', 'SELECT') "
                "AND has_column_privilege(current_user, 'admin.operator_environments', 'active', 'UPDATE') "
                "AND has_column_privilege(current_user, 'admin.operator_environments', 'version', 'UPDATE') "
                "AND NOT has_table_privilege(current_user, 'admin.operator_environments', 'INSERT') "
                "AND NOT has_table_privilege(current_user, 'admin.operator_environments', 'DELETE') "
                "AND has_column_privilege(current_user, 'admin.operators', 'active', 'UPDATE') "
                "AND has_column_privilege(current_user, 'admin.operators', 'version', 'UPDATE') "
                "AND has_table_privilege(current_user, 'admin.audit_events', 'INSERT') "
                "AND has_table_privilege(current_user, 'admin.role_grants', 'SELECT') "
                "AND has_table_privilege(current_user, 'admin.role_grants', 'INSERT') "
                "AND has_table_privilege(current_user, 'admin.role_grants', 'DELETE') "
                "AND has_table_privilege(current_user, 'admin.oidc_states', 'SELECT') "
                "AND has_table_privilege(current_user, 'admin.oidc_states', 'INSERT') "
                "AND has_table_privilege(current_user, 'admin.oidc_states', 'DELETE') "
                "AND has_table_privilege(current_user, 'admin.mutation_keys', 'INSERT') "
                "AND has_table_privilege(current_user, 'admin.mutation_keys', 'SELECT') "
                "AND has_function_privilege(current_user, 'admin.read_audit_events(integer,text)', 'EXECUTE') "
                "AND to_regprocedure('admin.read_audit_events(integer)') IS NULL "
                "AND NOT has_any_column_privilege(current_user, 'admin.audit_events', 'SELECT') "
                "AND NOT has_any_column_privilege(current_user, 'admin.audit_events', 'UPDATE') "
                "AND NOT has_table_privilege(current_user, 'admin.audit_events', 'DELETE') "
                "AND NOT has_table_privilege(current_user, 'admin.audit_events', 'TRUNCATE') AS runtime_ready",
            ).fetchone()
            if not privileges["runtime_ready"]:
                raise RuntimeError("admin runtime privileges are incomplete")
        return True

    @staticmethod
    def digest(session_id: str) -> bytes:
        return hashlib.sha256(session_id.encode()).digest()
