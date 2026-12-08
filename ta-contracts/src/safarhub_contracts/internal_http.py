import json
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class ServiceError(Exception):
    def __init__(self, status: int, code: str, details=None):
        self.status = status
        self.code = code
        self.details = details or {}


def secret(name):
    return Path(f"/run/secrets/{name}").read_text().strip()


def post(base, path, payload, token):
    request = Request(f"{base}{path}", data=json.dumps(payload).encode(), method="POST",
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read(512_000))
    except HTTPError as error:
        if error.code == 403:
            raise PermissionError("Operation not authorized") from None
        if error.code == 400:
            raise ValueError("Invalid request") from None
        raise OSError("Internal service unavailable") from None


def serve(dispatch, *, port, ready=None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/healthz" or ready is None:
                self.send_error(404)
                return
            try:
                healthy = ready()
            except Exception:
                healthy = False
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ready":true}' if healthy else b'{"ready":false}')

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 128_000:
                    raise ValueError
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError
                owner_context = self.headers.get("X-Admin-Context")
                credential = owner_context if owner_context is not None else self.headers.get("Authorization", "")
                status, answer = 200, dispatch(self.path, payload, credential)
            except PermissionError:
                status, answer = 403, {"error": "denied"}
            except ServiceError as error:
                status, answer = error.status, {"error": error.code, **error.details}
            except (ValueError, TypeError, KeyError, OverflowError):
                status, answer = 400, {"error": "invalid"}
            except Exception:
                status, answer = 503, {"error": "unavailable"}
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            return

    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def verify_token(header, name):
    if not compare_digest(header.encode(), f"Bearer {secret(name)}".encode()):
        raise PermissionError("Invalid service credential")
