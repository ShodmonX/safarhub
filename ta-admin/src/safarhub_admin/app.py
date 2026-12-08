from __future__ import annotations

import asyncio
import csv
import io
import os
import re
import secrets
import threading
import time
from hmac import compare_digest
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.error import URLError
from urllib.request import urlopen
from uuid import UUID
from safarhub_contracts.audit_refs import opaque_actor_ref

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .auth import Operator, is_expired
from .database import PostgresRepository
from .grants import ENVIRONMENTS, Grant, ROLE_NAMES, has_grant
from .oidc import OIDCError, discover, exchange_code, pkce_pair, validate_id_token
from .owner_api import OWNER_ROUTES, OwnerServiceError, request_owner

SESSION_COOKIE = "admin_session"
CSRF_COOKIE = "admin_csrf"
LOGIN_CSRF_COOKIE = "admin_login_csrf"
OIDC_FLOW_COOKIE = "admin_oidc_flow"
SESSION_SECONDS = 8 * 60 * 60
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_WINDOW = 60
READINESS_TIMEOUT = 2.5
HEALTH_PROBE_TIMEOUT = 2.0
NAV_ITEMS = (
    ("Bosh sahifa", "/", "dashboard"),
    ("Ko‘rik navbati", "/reviews", "REVIEWER"),
    ("Reys katalogi", "/catalog", "REVIEWER"),
    ("Joylar va yo‘nalishlar", "/routes", "ROUTE_EDITOR"),
    ("Manbalar va rozilik", "/sources", "SOURCE_ADMIN"),
    ("AI ishlovi", "/parsing", "OPS"),
    ("Booking", "/booking", "BOOKING_SUPPORT"),
    ("Operatsiyalar", "/operations", "OPS"),
    ("Relizlar", "/releases", "RELEASE_APPROVER"),
    ("Access", "/access", "ACCESS_ADMIN"),
    ("Audit", "/audit", "AUDITOR"),
)
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class BoundedReadOnlyExecutor:
    def __init__(self, capacity: int, thread_name_prefix: str):
        self._executor = ThreadPoolExecutor(max_workers=capacity, thread_name_prefix=thread_name_prefix)
        self._slots = threading.BoundedSemaphore(capacity)

    async def run(self, function, *args, timeout: float):
        if not self._slots.acquire(blocking=False):
            raise RuntimeError("read-only worker capacity exhausted")
        try:
            worker = self._executor.submit(function, *args)
        except BaseException:
            self._slots.release()
            raise
        worker.add_done_callback(lambda _worker: self._slots.release())
        async with asyncio.timeout(timeout):
            return await asyncio.shield(asyncio.wrap_future(worker))

    def shutdown(self):
        self._executor.shutdown(wait=False, cancel_futures=True)


def create_app(config: dict | None = None, repository=None) -> FastAPI:
    config = dict(config or {})
    environment = config.get("environment", os.environ.get("SAFARHUB_ENV"))
    if environment not in ENVIRONMENTS:
        raise RuntimeError("SAFARHUB_ENV must be exactly dev, test, or prod")
    testing = bool(config.get("testing"))
    dev_login = config.get("dev_login", os.environ.get("ADMIN_DEV_LOGIN") == "1" or testing)
    if not testing and (environment != "dev" or not dev_login):
        oidc = _oidc_config(config, environment)
        if not oidc:
            raise RuntimeError("Admin app requires explicit dev configuration or complete OIDC configuration")
    if testing and repository is None:
        raise RuntimeError("Test mode requires an isolated repository fixture")

    repo = repository or PostgresRepository()
    rate_limits: dict[str, list[dict[str, object]]] = {}
    readiness_capacity = max(1, int(config.get("readiness_concurrency", 1)))
    readiness_executor = BoundedReadOnlyExecutor(readiness_capacity, "admin-readiness")
    probe_capacity = max(1, int(config.get("health_probe_concurrency", 2)))
    probe_executor = BoundedReadOnlyExecutor(probe_capacity, "admin-health-probe")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_event_handler("shutdown", readiness_executor.shutdown)
    app.add_event_handler("shutdown", probe_executor.shutdown)

    @app.get("/healthz")
    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @app.get("/readyz")
    async def readyz(request: Request) -> Response:
        try:
            ready = await readiness_executor.run(
                repo.health, timeout=config.get("readiness_timeout", READINESS_TIMEOUT),
            )
            if ready is False:
                raise RuntimeError("admin runtime is not ready")
        except Exception:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request) -> Response:
        token = secrets.token_urlsafe(32)
        response = TEMPLATES.TemplateResponse(
            request=request, name="login.html",
            context={"csrf_token": token, "error": "", "oidc_enabled": bool(_oidc_config(config, environment)),
                     "dev_login": (environment == "dev" or testing) and dev_login},
        )
        _set_cookie(response, LOGIN_CSRF_COOKIE, token, secure=_secure_cookie(request, config, environment), httponly=False)
        return response

    @app.post("/login")
    async def login(request: Request) -> Response:
        if (environment != "dev" and not testing) or not dev_login:
            return JSONResponse({"error": "password_login_disabled"}, status_code=403)
        form = await _form(request)
        csrf_cookie = request.cookies.get(LOGIN_CSRF_COOKIE, "")
        if not csrf_cookie or not secrets.compare_digest(csrf_cookie, form.get("csrf_token", "")) or not _same_origin(request):
            return JSONResponse({"error": "csrf_rejected"}, status_code=403)

        now = config.get("monotonic_clock", time.monotonic)()
        address = request.client.host if request.client else "unknown"
        attempts = [
            entry for entry in rate_limits.get(address, [])
            if entry["pending"] or now - entry["stamp"] < RATE_LIMIT_WINDOW
        ]
        if len(attempts) >= RATE_LIMIT_ATTEMPTS:
            rate_limits[address] = attempts
            return JSONResponse({"error": "login_rate_limited"}, status_code=429)
        reservation = {"stamp": now, "pending": True}
        attempts.append(reservation)
        rate_limits[address] = attempts

        username = form.get("username", "")[:120]
        password = form.get("password", "")
        try:
            operator = await run_in_threadpool(repo.check_password, username, password, environment)
        except asyncio.CancelledError:
            reservation["pending"] = False
            raise
        except Exception:
            operator = None
        if operator is None:
            reservation["pending"] = False
            try:
                await run_in_threadpool(repo.audit_event, "login_failed", username or "unknown", environment)
            except Exception:
                pass
            return TEMPLATES.TemplateResponse(
                request=request, name="login.html",
                context={
                    "csrf_token": csrf_cookie,
                    "error": "Kirish ma’lumotlari noto‘g‘ri yoki operator faol emas.",
                    "oidc_enabled": bool(_oidc_config(config, environment)),
                    "dev_login": (environment == "dev" or testing) and dev_login,
                },
                status_code=401,
            )

        remaining = [entry for entry in rate_limits.get(address, []) if entry is not reservation]
        if remaining:
            rate_limits[address] = remaining
        else:
            rate_limits.pop(address, None)
        return await _establish_session(request, repo, operator, secure=_secure_cookie(request, config, environment), environment=environment)

    @app.get("/auth/oidc/login")
    async def oidc_login(request: Request) -> Response:
        oidc = _oidc_config(config, environment)
        if not oidc:
            return JSONResponse({"error": "oidc_unavailable"}, status_code=503)
        try:
            allow_http = (testing and oidc.get("allow_http_test", False)) or (environment == "dev" and oidc.get("allow_http_local", False))
            metadata = await run_in_threadpool(discover, oidc["issuer"], allow_http=allow_http)
            state, nonce, binding = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            verifier, challenge = pkce_pair()
            await run_in_threadpool(
                repo.store_oidc_state, state, nonce, verifier, binding,
                environment, datetime.now(timezone.utc) + timedelta(minutes=5),
            )
        except Exception:
            return JSONResponse({"error": "oidc_unavailable"}, status_code=503)
        from urllib.parse import urlencode
        location = metadata["authorization_endpoint"] + "?" + urlencode({
            "response_type": "code", "client_id": oidc["client_id"], "redirect_uri": oidc["redirect_uri"],
            "scope": "openid", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
            "acr_values": " ".join(sorted(oidc["accepted_acr"])), "max_age": "300",
        })
        response = RedirectResponse(location, status_code=303)
        _set_cookie(response, OIDC_FLOW_COOKIE, binding, secure=_secure_cookie(request, config, environment),
                    httponly=True, max_age=300)
        return response

    @app.get("/auth/oidc/callback")
    async def oidc_callback(request: Request) -> Response:
        oidc = _oidc_config(config, environment)
        state, code = request.query_params.get("state", ""), request.query_params.get("code", "")
        binding = request.cookies.get(OIDC_FLOW_COOKIE, "")
        if not oidc or not state or not code or not binding or request.query_params.get("error"):
            return JSONResponse({"error": "identity_rejected"}, status_code=401)
        try:
            transaction = await run_in_threadpool(repo.consume_oidc_state, state, binding, environment)
            if not transaction:
                raise OIDCError("invalid or replayed state")
            allow_http = (testing and oidc.get("allow_http_test", False)) or (environment == "dev" and oidc.get("allow_http_local", False))
            metadata = await run_in_threadpool(discover, oidc["issuer"], allow_http=allow_http)
            test_exchange = config.get("oidc_exchange_code") if testing else None
            if test_exchange:
                tokens = await run_in_threadpool(
                    test_exchange, metadata, code=code, redirect_uri=oidc["redirect_uri"],
                    client_id=oidc["client_id"], verifier=transaction["verifier"], allow_http=allow_http,
                )
            else:
                secret = Path(oidc["client_secret_file"]).read_text().strip()
                tokens = await run_in_threadpool(
                    exchange_code, metadata, code=code, redirect_uri=oidc["redirect_uri"],
                    client_id=oidc["client_id"], client_secret=secret, verifier=transaction["verifier"],
                    allow_http=allow_http,
                )
            jwks = await run_in_threadpool(_load_jwks, metadata["jwks_uri"], allow_http=allow_http)
            identity = validate_id_token(
                tokens.get("id_token", ""), jwks, issuer=oidc["issuer"], audience=oidc["client_id"],
                nonce=transaction["nonce"], accepted_acr=oidc["accepted_acr"],
            )
            operator = await run_in_threadpool(
                repo.get_oidc_operator, identity["issuer"], identity["subject"], environment,
            )
            if operator is None:
                raise OIDCError("identity is not pre-registered")
        except Exception:
            response = JSONResponse({"error": "identity_rejected"}, status_code=401)
            response.delete_cookie(OIDC_FLOW_COOKIE, path="/", secure=_secure_cookie(request, config, environment), samesite="lax")
            return response
        return await _establish_session(request, repo, operator, secure=_secure_cookie(request, config, environment), environment=environment)

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request) -> Response:
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return RedirectResponse("/login", status_code=303)
        if environment == "dev" and not principal.scope.get("dashboard"):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        period = request.query_params.get("period", "7d")
        if period not in {"24h", "7d", "30d"}:
            period = "7d"
        statuses = await _service_statuses(config, probe_executor)
        nav = _navigation(principal, environment, current="/")
        review_cases = None
        if _has_role(principal, "REVIEWER", environment):
            try:
                queue = await run_in_threadpool(request_owner, config, operation="reviews",
                                                payload={"state": "OPEN"}, principal=principal,
                                                environment=environment)
                review_cases = queue.get("cases", [])
            except Exception:
                review_cases = None
        return TEMPLATES.TemplateResponse(
            request=request, name="dashboard.html",
            context={"operator": principal, "statuses": statuses, "nav_items": nav,
                     "csrf_token": session.csrf_token, "review_cases": review_cases,
                     "period": period, "requested_at": datetime.now(timezone.utc).isoformat()},
        )

    @app.get("/operations", response_class=HTMLResponse)
    async def operations_page(request: Request) -> Response:
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return RedirectResponse("/login", status_code=303)
        if not _has_role(principal, "OPS", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        statuses = await _service_statuses(config, probe_executor)
        parsing = None
        dead_letters = []
        owner_metrics = {}
        catalog_ops = None
        try:
            result = await run_in_threadpool(request_owner, config, operation="parsing", payload={},
                                             principal=principal, environment=environment)
            attempts = result.get("attempts", [])
            parsing = {"attempts": len(attempts), "unknown": sum(r.get("result") == "UNKNOWN" for r in attempts),
                       "failed": sum(r.get("result") == "FAILED" for r in attempts),
                       "permission_missing": sum(r.get("error_code") == "AI_PERMISSION_MISSING" for r in attempts)}
        except Exception:
            pass
        try:
            result = await run_in_threadpool(request_owner, config, operation="operations", payload={},
                                             principal=principal, environment=environment)
            catalog_ops = result
            dead_letters = result.get("dead_letters", [])
        except Exception:
            dead_letters = None
        try:
            raw_ops = await run_in_threadpool(request_owner, config, operation="raw-operations", payload={},
                                              principal=principal, environment=environment)
            owner_metrics["Raw ingest"] = raw_ops.get("metrics", {})
        except Exception:
            owner_metrics["Raw ingest"] = None
        owner_metrics["Katalog"] = catalog_ops.get("metrics", {}) if catalog_ops else None
        return TEMPLATES.TemplateResponse(request=request, name="operations.html", context={
            "operator": principal, "statuses": statuses, "parsing": parsing, "dead_letters": dead_letters,
            "owner_metrics": owner_metrics,
            "csrf_token": session.csrf_token,
            "nav_items": _navigation(principal, environment, current="/operations"),
        })

    @app.get("/api/admin/v1/operations")
    async def operations_api(request: Request) -> Response:
        try:
            principal, _session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not _has_role(principal, "OPS", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        statuses = await _service_statuses(config, probe_executor)
        return JSONResponse({"environment": environment,
                             "services": [{"name": name, "healthy": healthy} for name, healthy in statuses]})

    @app.get("/api/admin/v1/operations/replay/{job_id}")
    async def replay_status_api(job_id: str, request: Request) -> Response:
        try:
            principal, _session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not _has_role(principal, "OPS", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        try:
            canonical_job_id = str(UUID(job_id))
        except (TypeError, ValueError):
            return JSONResponse({"error": "invalid"}, status_code=400)
        try:
            result = await run_in_threadpool(
                request_owner, config, operation="operations",
                payload={"action": "replay-status", "job_id": canonical_job_id},
                principal=principal, environment=environment,
            )
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except OwnerServiceError as error:
            return JSONResponse({"error": str(error), **error.details}, status_code=error.status,
                                headers={"Cache-Control": "no-store"})
        except RuntimeError as error:
            status = 404 if str(error) == "not_found" else 403 if str(error) == "scope" else 503
            return JSONResponse({"error": str(error)}, status_code=status,
                                headers={"Cache-Control": "no-store"})
        except Exception:
            return JSONResponse({"error": "owner_unavailable"}, status_code=503,
                                headers={"Cache-Control": "no-store"})

    @app.get("/api/admin/v1/me")
    async def me(request: Request) -> Response:
        try:
            principal, _session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        return JSONResponse({
            "username": principal.username,
            "scope": sorted(k for k, v in principal.scope.items() if v),
            "grants": [g.__dict__ for g in principal.grants], "version": principal.version,
        })

    @app.post("/internal/catalog/replay-authorize")
    async def replay_authorize(request: Request) -> Response:
        try:
            token = config.get("internal_token")
            if token is None:
                token = (Path(os.environ.get("SAFARHUB_SECRET_DIR", "/run/secrets")) /
                         "admin_internal_token").read_text().strip()
            if not compare_digest(request.headers.get("Authorization", ""), f"Bearer {token}"):
                return JSONResponse({"error": "denied"}, status_code=403)
            payload = await request.json()
            if (not isinstance(payload, dict) or set(payload) != {"actor", "environment", "source_id"}
                    or payload["environment"] != environment
                    or any(not isinstance(payload[key], str) or not payload[key] or len(payload[key]) > 160
                           for key in ("actor", "environment", "source_id"))):
                return JSONResponse({"error": "invalid"}, status_code=400)
            principal = await run_in_threadpool(repo.get_operator, payload["actor"], environment)
            grants = principal.grants if principal is not None else ()
            catalog = has_grant(grants, "OPS", environment, "service", "catalog")
            source = has_grant(grants, "OPS", environment, "source", payload["source_id"])
            return JSONResponse({"allowed": bool(principal is not None and catalog and source)})
        except Exception:
            return JSONResponse({"error": "unavailable"}, status_code=503)

    owner_roles = {
        "reviews": "REVIEWER", "catalog": "REVIEWER", "routes": "ROUTE_EDITOR", "sources": "SOURCE_ADMIN",
        "parsing": "OPS", "booking": "BOOKING_SUPPORT", "release-status": "RELEASE_APPROVER",
    }

    async def owner_read(operation: str, request: Request, *, page: bool) -> Response:
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return RedirectResponse("/login", status_code=303) if page else JSONResponse(
                {"error": "authentication_required"}, status_code=401)
        evidence_catalog_view = operation == "catalog" and request.query_params.get("evidence_id")
        if (not evidence_catalog_view and not _has_role(principal, owner_roles[operation], environment)):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        if evidence_catalog_view and not _has_role(principal, "OPS", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        payload = {key: value[:120] for key, value in request.query_params.items()
                   if key in {"q", "state", "origin", "destination", "date", "period", "from", "to",
                              "after", "source_id", "case_ref", "offer_index", "action", "job_id", "evidence_id",
                              "reservation_id"}}
        if evidence_catalog_view:
            payload["action"] = "evidence"
        if operation == "release-status":
            scoped = [g.scope_id for g in principal.grants if g.role == "RELEASE_APPROVER"
                      and g.environment == environment and g.scope_type == "service"]
            if any(g.role == "RELEASE_APPROVER" and g.environment == environment
                   and g.scope_type == "global" for g in principal.grants):
                scoped = _release_services(config)
            payload = {"services": sorted(set(scoped))}
        if operation == "reviews" and payload.get("case_ref"):
            payload["action"] = "detail"
        elif operation == "reviews" and payload.get("action") == "detail":
            return JSONResponse({"error": "invalid"}, status_code=400)
        try:
            result = await run_in_threadpool(
                request_owner, config, operation=operation, payload=payload,
                principal=principal, environment=environment,
            )
        except OwnerServiceError as error:
            if not page:
                return JSONResponse({"error": error.code}, status_code=error.status)
            if operation == "reviews" and payload.get("case_ref"):
                return JSONResponse({"error": error.code}, status_code=error.status)
            result = None
        except Exception:
            if not page or (operation == "reviews" and payload.get("case_ref")):
                return JSONResponse({"error": "owner_unavailable"}, status_code=503)
            result = None
        if not page:
            accepted = operation == "operations" and result.get("status") in {"PENDING", "RUNNING"}
            return JSONResponse(result, status_code=202 if accepted else 200)
        if operation == "reviews" and payload.get("action") == "detail":
            return TEMPLATES.TemplateResponse(request=request, name="review_detail.html", context={
                "detail": result, "operator": principal,
                "csrf_token": session.csrf_token,
                "nav_items": _navigation(principal, environment, current="/reviews"),
            })
        if result is None:
            page_path = {"release-status": "/releases"}.get(operation, f"/{operation}")
            return TEMPLATES.TemplateResponse(
                request=request, name="owner.html",
                context={"title": {"reviews": "Ko‘rik navbati", "catalog": "Reys katalogi",
                                   "routes": "Joylar va yo‘nalishlar", "sources": "Manbalar va rozilik",
                                   "parsing": "AI ishlovi tarixi", "booking": "Booking nazorati",
                                   "release-status": "Reliz holati"}[operation],
                         "operation": operation, "operator": principal, "csrf_token": session.csrf_token,
                         "rows": [], "error": "Xizmat hozircha mavjud emas. Bu sahifadan yozish amallari bloklangan.",
                         "nav_items": _navigation(principal, environment, current=page_path),
                         "filters": dict(request.query_params)},
                status_code=503,
            )
        rows = result.get({"reviews": "cases", "catalog": "trips", "routes": "routes",
                           "sources": "sources", "parsing": "attempts", "booking": "bookings",
                           "release-status": "deployments"}[operation], [])
        page_path = {"release-status": "/releases"}.get(operation, f"/{operation}")
        return TEMPLATES.TemplateResponse(
            request=request, name="owner.html",
            context={"title": {"reviews": "Ko‘rik navbati", "catalog": "Reys katalogi",
                               "routes": "Joylar va yo‘nalishlar", "sources": "Manbalar va rozilik",
                               "parsing": "AI ishlovi tarixi", "booking": "Booking nazorati",
                               "release-status": "Reliz holati"}[operation],
                     "operation": operation, "operator": principal, "csrf_token": session.csrf_token,
                     "rows": _safe_owner_rows(operation, rows),
                     "columns": _owner_columns(operation), "error": "",
                     "nav_items": _navigation(principal, environment, current=page_path),
                     "filters": dict(request.query_params),
                     "next_page": ("?" + urlencode({**dict(request.query_params),
                                                        "after": result["next_cursor"]})
                                   if result.get("next_cursor") else None),
                     "source_options": _source_options(_safe_owner_rows(operation, rows)),
                     "alias_conflicts": result.get("alias_conflicts", []),
                     "driver_challenges": result.get("driver_challenges", []),
                     "booking_trips": result.get("trips", []),
                     "booking_requests": result.get("requests", []),
                     "booking_actions": result.get("admin_actions", []),
                     "release_history": result.get("history", []),
                     "can_review_driver": any(
                         grant.role == "BOOKING_SUPPORT" and grant.environment == environment
                         and grant.scope_type == "service" and grant.scope_id == "booking.driver_review"
                         for grant in principal.grants
                     ),
                     "can_manage_aliases": _has_global_role(principal, "ROUTE_EDITOR", environment)},
        )

    def owner_endpoint(operation, page):
        async def endpoint(request: Request):
            return await owner_read(operation, request, page=page)
        return endpoint

    for operation, path in (("reviews", "/reviews"), ("catalog", "/catalog"),
                            ("routes", "/routes"), ("sources", "/sources"),
                            ("parsing", "/parsing"), ("booking", "/booking"),
                            ("release-status", "/releases")):
        app.add_api_route(path, owner_endpoint(operation, True), methods=["GET"],
                          response_class=HTMLResponse, name=f"{operation}_page")
        app.add_api_route(f"/api/admin/v1/{operation}", owner_endpoint(operation, False),
                          methods=["GET"], name=f"{operation}_list")

    @app.post("/api/admin/v1/owner/{operation}")
    async def owner_mutate(operation: str, request: Request) -> Response:
        if operation not in {"reviews", "routes", "import-preview", "import-apply", "revoke", "booking", "operations"}:
            return JSONResponse({"error": "invalid_operation"}, status_code=404)
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None or session is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        role = ("REVIEWER" if operation == "reviews" else "ROUTE_EDITOR" if operation == "routes"
                else "BOOKING_SUPPORT" if operation == "booking" else "OPS" if operation == "operations"
                else "SOURCE_ADMIN")
        if not _has_role(principal, role, environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        form = await _form(request)
        if not _valid_csrf(request, session, form.get("csrf_token", "")) or not _same_origin(request):
            return JSONResponse({"error": "csrf_rejected"}, status_code=403)
        if not request.headers.get("if-match"):
            return JSONResponse({"error": "if_match_required"}, status_code=428)
        if not request.headers.get("idempotency-key"):
            return JSONResponse({"error": "idempotency_key_required"}, status_code=400)
        payload = {key: value for key, value in form.items() if key != "csrf_token"}
        payload.update({"if_match": request.headers["if-match"],
                        "idempotency_key": request.headers["idempotency-key"]})
        if operation == "operations" and payload.get("action") != "replay":
            return JSONResponse({"error": "invalid_action"}, status_code=400)
        try:
            result = await run_in_threadpool(
                request_owner, config, operation=operation, payload=payload,
                principal=principal, environment=environment,
            )
            if (operation == "operations" and payload.get("action") == "replay"
                    and result.get("status") in {"PENDING", "RUNNING"}):
                try:
                    status_url = f"/api/admin/v1/operations/replay/{UUID(result['job_id'])}"
                except (KeyError, TypeError, ValueError):
                    return JSONResponse({"error": "invalid_owner_response"}, status_code=502)
                result = {**result, "status_url": status_url}
                return JSONResponse(result, status_code=202,
                                    headers={"Location": status_url, "Cache-Control": "no-store"})
            return JSONResponse(result)
        except OwnerServiceError as error:
            return JSONResponse({"error": str(error), **error.details}, status_code=error.status)
        except RuntimeError as error:
            reason = str(error)
            status = (404 if reason == "not_found" else 412 if reason == "stale"
                      else 409 if reason == "conflict" or reason.endswith("_conflict")
                      else 403 if reason == "scope" else 422)
            return JSONResponse({"error": reason}, status_code=status)
        except Exception:
            return JSONResponse({"error": "owner_unavailable"}, status_code=503)

    @app.get("/api/admin/v1/access")
    async def access_list(request: Request) -> Response:
        try:
            principal, _ = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not _has_role(principal, "ACCESS_ADMIN", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        try:
            return JSONResponse({"operators": await run_in_threadpool(repo.list_operators, environment, principal.username)})
        except Exception:
            return JSONResponse({"error": "access_unavailable"}, status_code=503)

    @app.get("/access", response_class=HTMLResponse)
    async def access_page(request: Request) -> Response:
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return RedirectResponse("/login", status_code=303)
        if not _has_role(principal, "ACCESS_ADMIN", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        try:
            operators = await run_in_threadpool(repo.list_operators, environment, principal.username)
        except Exception:
            return JSONResponse({"error": "access_unavailable"}, status_code=503)
        return TEMPLATES.TemplateResponse(request=request, name="access.html", context={
            "operators": operators, "csrf_token": session.csrf_token,
            "roles": sorted(ROLE_NAMES),
            "can_manage_membership": _has_global_role(principal, "ACCESS_ADMIN", environment),
        })

    @app.post("/api/admin/v1/access/{username}")
    async def access_mutate(username: str, request: Request) -> Response:
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None or session is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not _has_role(principal, "ACCESS_ADMIN", environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        form = await _form(request)
        if not _valid_csrf(request, session, form.get("csrf_token", "")) or not _same_origin(request):
            return JSONResponse({"error": "csrf_rejected"}, status_code=403)
        key = request.headers.get("idempotency-key", "")
        if not key or len(key) > 128:
            return JSONResponse({"error": "idempotency_key_required"}, status_code=400)
        if_match = request.headers.get("if-match", "")
        if not if_match:
            return JSONResponse({"error": "if_match_required"}, status_code=428)
        if not __import__("re").fullmatch(r'"[0-9]+"', if_match):
            return JSONResponse({"error": "invalid_if_match"}, status_code=400)
        reason_code = form.get("reason_code", "")
        try:
            version = int(if_match[1:-1])
            if form.get("version") and int(form["version"]) != version:
                return JSONResponse({"error": "version_conflict"}, status_code=412)
            action = form.get("action", "")
            if action in {"disable", "enable"}:
                grant = Grant("ACCESS_ADMIN", environment, "global", "*")
            elif action in {"grant", "revoke"}:
                grant = Grant(form.get("role", ""), environment, form.get("scope_type", ""), form.get("scope_id", ""))
            else:
                grant = None
            if not __import__("re").fullmatch(r"[a-z][a-z0-9_]{1,39}", reason_code):
                return JSONResponse({"error": "invalid_reason_code"}, status_code=422)
            digest = __import__("hashlib").sha256(
                f"{environment}|{username}|{version}|{action}|{grant}|{reason_code}".encode(),
            ).digest()
            result = await run_in_threadpool(
                repo.mutate_access, actor=principal.username, actor_grants=principal.grants,
                environment=environment, username=username, expected_version=version, action=action,
                grant=grant, idempotency_key=key, request_digest=digest, reason_code=reason_code,
                request_id=request.headers.get("x-request-id", secrets.token_urlsafe(12)),
            )
            return JSONResponse(result)
        except LookupError:
            return JSONResponse({"error": "operator_not_found"}, status_code=404)
        except PermissionError:
            return JSONResponse({"error": "operator_not_found"}, status_code=404)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=412 if str(error) == "version_conflict" else 409)
        except Exception:
            return JSONResponse({"error": "access_unavailable"}, status_code=503)

    async def read_scoped_audit(principal):
        events = []
        if _has_global_role(principal, "AUDITOR", environment):
            events.extend(await run_in_threadpool(repo.read_audit, 200, environment))
        if (_has_global_role(principal, "AUDITOR", environment)
                or has_grant(principal.grants, "AUDITOR", environment, "service", "catalog")):
            result = await run_in_threadpool(
                request_owner, config, operation="catalog-audit",
                payload={"action": "audit", "limit": 200},
                principal=principal, environment=environment,
            )
            events.extend(_catalog_audit_events(result.get("actions", [])))
        if (_has_global_role(principal, "AUDITOR", environment)
                or has_grant(principal.grants, "AUDITOR", environment, "service", "raw")):
            result = await run_in_threadpool(
                request_owner, config, operation="raw-audit",
                payload={"action": "audit", "limit": 200},
                principal=principal, environment=environment,
            )
            events.extend(_raw_audit_events(result.get("actions", [])))
        if has_grant(principal.grants, "AUDITOR", environment, "service", "booking"):
            result = await run_in_threadpool(
                request_owner, config, operation="booking-audit",
                payload={"action": "audit", "limit": 200},
                principal=principal, environment=environment,
            )
            events.extend(_booking_audit_events(result.get("actions", [])))
        return sorted(events, key=lambda event: event.get("occurred_at", ""), reverse=True)[:200]

    @app.get("/api/admin/v1/audit")
    async def audit_list(request: Request) -> Response:
        try:
            principal, _ = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not _can_read_audit(principal, environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        try:
            events = await read_scoped_audit(principal)
            return JSONResponse({"events": _filter_audit(events, request.query_params)})
        except Exception:
            return JSONResponse({"error": "audit_unavailable"}, status_code=503)

    @app.get("/api/admin/v1/audit.csv")
    async def audit_export(request: Request) -> Response:
        try:
            principal, _ = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not _can_read_audit(principal, environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        try:
            events = await read_scoped_audit(principal)
        except Exception:
            return JSONResponse({"error": "audit_unavailable"}, status_code=503)
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        fields = ("occurred_at", "action", "username", "subject_ref", "actor_ref", "request_ref",
                  "reason_code", "outcome", "prior_version", "new_version", "details")
        writer.writerow(fields)
        for event in _filter_audit(events, request.query_params):
            writer.writerow([_csv_cell(event.get(field)) for field in fields])
        return Response(output.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=safarhub-audit.csv",
                                 "Cache-Control": "no-store"})

    @app.get("/audit", response_class=HTMLResponse)
    async def audit_page(request: Request) -> Response:
        try:
            principal, _session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None:
            return RedirectResponse("/login", status_code=303)
        if not _can_read_audit(principal, environment):
            return JSONResponse({"error": "scope_required"}, status_code=403)
        try:
            events = _filter_audit(await read_scoped_audit(principal), request.query_params)
        except Exception:
            return JSONResponse({"error": "audit_unavailable"}, status_code=503)
        return TEMPLATES.TemplateResponse(request=request, name="audit.html", context={
            "events": events, "filters": dict(request.query_params),
            "export_url": "/api/admin/v1/audit.csv?" + urlencode(dict(request.query_params)),
            "operator": principal,
            "nav_items": _navigation(principal, environment, current="/audit"),
        })

    @app.post("/logout")
    async def logout(request: Request) -> Response:
        try:
            principal, session = await _authenticated(request, repo, environment)
        except AuthenticationUnavailable:
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        if principal is None or session is None:
            response = RedirectResponse("/login", status_code=303)
            _delete_auth_cookies(response, _secure_cookie(request, config, environment))
            return response
        form = await _form(request)
        if not _valid_csrf(request, session, form.get("csrf_token", "")) or not _same_origin(request):
            return JSONResponse({"error": "csrf_rejected"}, status_code=403)
        try:
            await run_in_threadpool(repo.revoke_session, session.session_id, principal.username, environment)
        except Exception:
            # Keep the browser's token so it cannot appear logged out while its session remains valid.
            return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
        response = RedirectResponse("/login", status_code=303)
        _delete_auth_cookies(response, _secure_cookie(request, config, environment))
        return response

    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.state.repository = repo
    return app


class AuthenticationUnavailable(Exception):
    pass


async def _authenticated(request: Request, repository, environment: str | None = None):
    session_id = request.cookies.get(SESSION_COOKIE, "")
    if not session_id:
        return None, None
    try:
        session = await run_in_threadpool(repository.get_session, session_id, environment)
        if session is None or is_expired(session, datetime.now(timezone.utc)):
            return None, None
        operator = await run_in_threadpool(repository.get_operator, session.username, environment)
    except Exception as error:
        raise AuthenticationUnavailable from error
    if operator is None:
        return None, None
    return operator, session


def _valid_csrf(request: Request, session, submitted: str) -> bool:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    return bool(cookie and secrets.compare_digest(cookie, session.csrf_token)
                and secrets.compare_digest(submitted, session.csrf_token))


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin:
        return origin.rstrip("/") == f"{request.url.scheme}://{request.url.netloc}".rstrip("/")
    referer = request.headers.get("referer")
    return not referer or referer.startswith(f"{request.url.scheme}://{request.url.netloc}/")


def _set_cookie(response, name, value, *, secure, httponly, max_age=None):
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=secure,
        httponly=httponly, samesite="lax",
    )


def _delete_auth_cookies(response, secure):
    for name, httponly in ((SESSION_COOKIE, True), (CSRF_COOKIE, False)):
        response.delete_cookie(name, path="/", secure=secure, httponly=httponly, samesite="lax")


async def _form(request: Request) -> dict[str, str]:
    from urllib.parse import parse_qs

    parsed = parse_qs((await request.body()).decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


async def _service_statuses(config, probe_executor):
    probes = config.get("health_probes", {
        "Raw ingest": "http://raw-api:8080/healthz",
        "Katalog": "http://catalog-api:8080/healthz",
    })
    labels = list(probes)
    results = await asyncio.gather(*(
        _probe_with_deadline(
            probes[label], config.get("health_probe_timeout", HEALTH_PROBE_TIMEOUT),
            probe_executor,
        )
        for label in labels
    ))
    return list(zip(labels, results))


async def _probe_with_deadline(url: str, timeout: float, probe_executor) -> bool:
    try:
        return bool(await probe_executor.run(_probe_service, url, timeout=timeout))
    except Exception:
        return False


def _probe_service(url: str) -> bool:
    try:
        with urlopen(url, timeout=1.5) as response:
            return 200 <= response.status < 300
    except (OSError, URLError, TimeoutError):
        return False


def operator_scope(operator: Operator, scope: str | None) -> bool:
    return bool(scope and operator.scope.get(scope))


def _has_role(operator: Operator, role: str, environment: str) -> bool:
    return has_grant(operator.grants, role, environment, "global", "*") or any(
        grant.role == role and grant.environment == environment for grant in operator.grants
    )


def _has_global_role(operator: Operator, role: str, environment: str) -> bool:
    return any(
        grant.role == role and grant.environment == environment
        and grant.scope_type == "global" and grant.scope_id == "*"
        for grant in operator.grants
    )


def _navigation(operator: Operator, environment: str, *, current: str) -> list[dict]:
    items = []
    for label, href, role in NAV_ITEMS:
        enabled = (operator_scope(operator, "dashboard") or bool(operator.grants)) if role == "dashboard" else (
            _has_role(operator, role, environment)
        )
        items.append({"label": label, "href": href if enabled else None,
                      "active": bool(enabled and href == current)})
    return items


def _owner_columns(operation: str) -> tuple[str, ...]:
    return {
        "reviews": ("case_ref", "offer_index", "reason", "state", "revision"),
        "catalog": ("origin", "destination", "date", "time_kind", "seats", "expires_at",
                    "evidence_id", "offer_index"),
        "routes": ("origin", "destination", "minimum_minutes", "maximum_minutes", "buffer_minutes", "revision", "mode", "status",
                   "effective_at", "provenance_actor", "provenance_reason", "direct_impact", "reposition_impact",
                   "recheck_assessment"),
        "sources": ("source_label", "proof_reference", "heartbeat", "last_matched_update",
                    "event_count", "last_update", "evidence_versions", "ingest_status", "active_grants",
                    "purposes", "effective_at", "expires_at", "erasure_status", "downstream_withdrawal"),
        "parsing": ("event_id", "evidence_id", "case_url", "catalog_url", "method", "provider", "model", "result", "error_code",
                    "latency_ms", "input_tokens", "output_tokens", "cost_micros", "has_trip", "has_review"),
        "booking": ("reservation_id", "trip_id", "count", "state", "version", "expires_at",
                    "driver_accepted", "passenger_accepted", "executed", "disputes",
                    "notifications_pending", "notifications_failed"),
        "release-status": ("service", "candidate_id", "environment", "image_digest", "contract_hash",
                           "migration_revision", "test_deployment_id", "receipt_status", "receipt_at",
                           "approval_status", "candidate_status", "deployed_at", "run_id", "actor",
                           "workflow_url", "snapshot_at"),
    }[operation]


def _release_services(config):
    configured = config.get("release_services")
    if configured is None:
        configured = os.environ.get("RELEASE_ADMIN_SERVICES", "")
        configured = configured.split(",") if configured else []
    if not isinstance(configured, (list, tuple, set)):
        return []
    values = sorted({value.strip() for value in configured if isinstance(value, str) and value.strip()})
    return values if all(re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", value) for value in values) else []


def _safe_owner_rows(operation: str, rows) -> list[dict]:
    fields = _owner_columns(operation)
    action_fields = {"reviews": ("case_ref", "offer_index", "revision"),
                     "booking": ("expected_version",),
                     "sources": ("source_id", "subject_ref", "revision")}.get(operation, ())
    safe = [{field: row[field] for field in (*fields, *action_fields) if field in row}
            for row in rows if isinstance(row, dict)]
    if operation == "booking":
        for item in safe:
            item["expected_version"] = item.get("version")
    return safe


def _source_options(rows):
    return list({row["source_id"]: row.get("source_label", row["source_id"])
                 for row in rows if row.get("source_id")}.items())


def _can_read_audit(operator, environment):
    return (_has_global_role(operator, "AUDITOR", environment)
            or has_grant(operator.grants, "AUDITOR", environment, "service", "catalog")
            or has_grant(operator.grants, "AUDITOR", environment, "service", "raw")
            or has_grant(operator.grants, "AUDITOR", environment, "service", "booking"))


def _booking_audit_events(rows):
    fields = ("actor_ref", "action", "target_ref", "expected_version", "new_version", "reason_code", "occurred_at")
    events = []
    for row in rows:
        if not isinstance(row, dict) or any(field not in row for field in fields):
            continue
        actor_ref = opaque_actor_ref("booking", row["actor_ref"])
        events.append({
            "occurred_at": row["occurred_at"], "action": row["action"],
            "username": actor_ref, "subject_ref": row["target_ref"],
            "actor_ref": actor_ref, "request_ref": None,
            "reason_code": row["reason_code"], "outcome": "SUCCEEDED",
            "prior_version": row["expected_version"], "new_version": row["new_version"],
            "details": {"service": "booking"},
        })
    return events


def _catalog_audit_events(rows):
    fields = ("actor_ref", "action", "target_ref", "reason_code", "outcome", "source_id",
              "job_id", "occurred_at")
    events = []
    for row in rows:
        if not isinstance(row, dict) or any(field not in row for field in fields):
            continue
        events.append({
            "occurred_at": row["occurred_at"], "action": row["action"],
            "username": opaque_actor_ref("catalog", row["actor_ref"]),
            "subject_ref": row["target_ref"], "actor_ref": opaque_actor_ref("catalog", row["actor_ref"]),
            "request_ref": row["job_id"], "reason_code": row["reason_code"],
            "outcome": row["outcome"], "prior_version": row.get("source_authorization_revision"),
            "new_version": None,
            "details": {"service": "catalog", "source_id": row["source_id"],
                        "job_id": row["job_id"],
                        "error_code": row.get("error_code")},
        })
    return events


def _raw_audit_events(rows):
    fields = ("actor_ref", "action", "target_ref", "source_id", "reason_code", "prior_revision",
              "new_revision", "occurred_at")
    events = []
    for row in rows:
        if not isinstance(row, dict) or any(field not in row for field in fields):
            continue
        events.append({
            "occurred_at": row["occurred_at"], "action": row["action"],
            "username": str(row["actor_ref"]), "subject_ref": row["target_ref"],
            "actor_ref": str(row["actor_ref"]), "request_ref": row.get("request_ref"),
            "reason_code": row["reason_code"], "outcome": "SUCCEEDED",
            "prior_version": row["prior_revision"], "new_version": row["new_revision"],
            "details": {"service": "raw", "source_id": row["source_id"]},
        })
    return events


def _filter_audit(events, filters):
    action, actor = filters.get("action", "")[:40], filters.get("actor", "")[:80]
    since, until = filters.get("since", "")[:40], filters.get("until", "")[:40]
    return [event for event in events
            if (not action or event.get("action") == action)
            and (not actor or actor.casefold() in str(event.get("username", "")).casefold()
                 or actor == str(event.get("actor_ref", "")))
            and (not since or str(event.get("occurred_at", "")) >= since)
            and (not until or str(event.get("occurred_at", "")) <= until)]


def _csv_cell(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        import json
        def protect_nested(item):
            if isinstance(item, str):
                return _csv_formula_prefix(item)
            if isinstance(item, list):
                return [protect_nested(value) for value in item]
            if isinstance(item, dict):
                return {key: protect_nested(value) for key, value in item.items()}
            return item
        value = json.dumps(protect_nested(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    text = str(value)
    return _csv_formula_prefix(text)


def _csv_formula_prefix(text):
    significant = text.lstrip(" \t\r\n")
    if significant.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _oidc_config(config: dict, environment: str | None) -> dict | None:
    raw = config.get("oidc")
    if raw is None:
        issuer = os.environ.get("ADMIN_OIDC_ISSUER", "")
        if not issuer:
            return None
        acr = os.environ.get("ADMIN_OIDC_ACCEPTED_ACR", "")
        raw = {
            "issuer": issuer, "client_id": os.environ.get("ADMIN_OIDC_CLIENT_ID", ""),
            "client_secret_file": os.environ.get("ADMIN_OIDC_CLIENT_SECRET_FILE", ""),
            "redirect_uri": os.environ.get("ADMIN_OIDC_REDIRECT_URI", ""),
            "accepted_acr": set(acr.split()),
            "allow_http_local": os.environ.get("ADMIN_OIDC_ALLOW_HTTP") == "1",
        }
    result = dict(raw)
    result["accepted_acr"] = set(result.get("accepted_acr", set()))
    required = ("issuer", "client_id", "client_secret_file", "redirect_uri")
    if any(not result.get(name) for name in required) or not result["accepted_acr"]:
        return None
    allow_http = environment == "dev" and bool(result.get("allow_http_local"))
    allow_http_test = bool(config.get("testing") and result.get("allow_http_test"))
    issuer_url, redirect_url = urlsplit(result["issuer"]), urlsplit(result["redirect_uri"])
    local_hosts = {"localhost", "127.0.0.1", "::1"}
    local_issuer = issuer_url.hostname in local_hosts
    local_redirect = redirect_url.hostname in local_hosts
    local_http = allow_http and local_issuer and local_redirect
    test_issuer_http = allow_http_test and local_issuer
    if (not issuer_url.hostname or issuer_url.username or issuer_url.password or issuer_url.query or issuer_url.fragment
            or not redirect_url.hostname or redirect_url.username or redirect_url.password or redirect_url.query or redirect_url.fragment):
        return None
    if issuer_url.scheme != "https" and not ((local_http or test_issuer_http) and issuer_url.scheme == "http"):
        return None
    if redirect_url.scheme != "https" and not (local_http and redirect_url.scheme == "http"):
        return None
    secret_file = Path(result["client_secret_file"])
    if not config.get("testing"):
        try:
            secret_file.relative_to("/run/secrets")
        except ValueError:
            return None
    if not config.get("testing"):
        try:
            if not secret_file.is_file() or not secret_file.read_text().strip():
                return None
        except OSError:
            return None
    if redirect_url.path != "/auth/oidc/callback":
        return None
    return result


def _secure_cookie(request: Request, config: dict, environment: str | None) -> bool:
    return bool(environment in {"test", "prod"} or config.get("secure_cookies", environment != "dev") or request.url.scheme == "https")


def _load_jwks(url: str, *, allow_http: bool = False) -> dict:
    from .oidc import _request_json

    return _request_json(url, allow_http=allow_http)


async def _establish_session(request: Request, repository, operator: Operator, *, secure: bool,
                             environment: str | None = None) -> Response:
    session_id = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=SESSION_SECONDS)
    try:
        await run_in_threadpool(
            repository.rotate_session, request.cookies.get(SESSION_COOKIE), operator,
            session_id, csrf_token, expires_at, environment or "dev",
        )
    except Exception:
        return JSONResponse({"error": "authentication_unavailable"}, status_code=503)
    response = RedirectResponse("/", status_code=303)
    _set_cookie(response, SESSION_COOKIE, session_id, secure=secure, httponly=True, max_age=SESSION_SECONDS)
    _set_cookie(response, CSRF_COOKIE, csrf_token, secure=secure, httponly=False, max_age=SESSION_SECONDS)
    response.delete_cookie(LOGIN_CSRF_COOKIE, path="/", secure=secure, samesite="lax")
    response.delete_cookie(OIDC_FLOW_COOKIE, path="/", secure=secure, samesite="lax")
    return response
