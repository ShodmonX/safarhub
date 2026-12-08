import json
import base64
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .agent import ReleaseError
from .test_receipts import canonical, match


class ReleaseHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, agent, *, admin_verify_key=None, environment="prod"):
        self.agent = agent
        self.admin_verify_key = admin_verify_key
        self.environment = environment
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, format, *args):
        # The persistent release audit is the request log. It excludes token and request body.
        pass

    def _reply(self, status, payload):
        self._send(status, "application/json", canonical(payload))

    def _send(self, status, content_type, response):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(response)

    def do_GET(self):
        if self.path == "/metrics":
            self._send(HTTPStatus.OK, "text/plain; version=0.0.4", self.server.agent.metrics().encode("ascii"))
        else:
            self._reply(HTTPStatus.NOT_FOUND, {"status": "not_found"})

    def do_POST(self):
        if self.path == "/admin/status":
            self._admin_status()
            return
        if self.path not in {"/deploy", "/rollback"}:
            self._reply(HTTPStatus.NOT_FOUND, {"status": "not_found"})
            return
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        if scheme.casefold() != "bearer" or not token:
            self._reply(HTTPStatus.UNAUTHORIZED, {"status": "unauthorized"})
            return
        try:
            count = int(self.headers["Content-Length"])
            if not 0 < count <= 4096 or self.headers.get_content_type() != "application/json":
                raise ValueError
            raw = self.rfile.read(count)
            request = json.loads(raw)
            if set(request) != {"candidate_id", "change_reason"} or not match(r"[a-f0-9]{64}", request["candidate_id"]):
                raise ValueError
        except (ValueError, KeyError, TypeError, TimeoutError):
            self._reply(HTTPStatus.BAD_REQUEST, {"status": "invalid_request"})
            return
        operation = self.server.agent.approve_and_deploy if self.path == "/deploy" else self.server.agent.approve_and_rollback
        try:
            result = operation(token, request["candidate_id"], request["change_reason"])
        except ReleaseError:
            self._reply(HTTPStatus.FORBIDDEN, {"status": "rejected"})
            return
        except Exception:
            self._reply(HTTPStatus.SERVICE_UNAVAILABLE, {"status": "unavailable"})
            return
        status = HTTPStatus.OK if result.status == "succeeded" else HTTPStatus.CONFLICT
        self._reply(status, asdict(result))

    def _admin_status(self):
        from nacl.signing import VerifyKey
        from safarhub_contracts.internal_admin import verify_context
        try:
            count = int(self.headers["Content-Length"])
            if not 0 < count <= 4096 or self.headers.get_content_type() != "application/json":
                raise ValueError
            payload = json.loads(self.rfile.read(count))
            if not isinstance(payload, dict) or set(payload) != {"services"}:
                raise ValueError
            if self.server.admin_verify_key is None:
                raise PermissionError
            claims = verify_context(self.headers.get("X-Admin-Context", ""), self.server.admin_verify_key,
                                    environment=self.server.environment, audience="release",
                                    route="/admin/status", payload=payload)
            grants = [g for g in claims["grants"] if g.get("role") == "RELEASE_APPROVER"
                      and g.get("environment") == self.server.environment]
            requested = set(payload["services"])
            allowed = {g.get("scope_id") for g in grants if g.get("scope_type") == "service"}
            if any(g.get("scope_type") == "global" for g in grants):
                allowed = set(self.server.agent.receipt_keys)
            if not requested or not requested.issubset(allowed):
                raise PermissionError
            self._reply(HTTPStatus.OK, self.server.agent.admin_snapshot(sorted(requested)))
        except PermissionError:
            self._reply(HTTPStatus.FORBIDDEN, {"error": "scope"})
        except Exception:
            self._reply(HTTPStatus.BAD_REQUEST, {"error": "invalid"})
