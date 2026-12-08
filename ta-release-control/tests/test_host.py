import json
from nacl.signing import SigningKey
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from ta_release_control.agent import ReleaseError
from ta_release_control.host import ReleaseHTTPServer
from ta_release_control.store import DeploymentResult
from safarhub_contracts.internal_admin import issue_context


class Agent:
    def __init__(self):
        self.requests = []

    def approve_and_deploy(self, token, candidate_id, reason):
        self.requests.append((token, candidate_id, reason))
        if token != "signed-token":
            raise ReleaseError("host-only error details")
        return DeploymentResult(candidate_id, "succeeded", "sha256:" + "a" * 64, None)

    receipt_keys = {"ta-raw-ingest": object()}

    def admin_snapshot(self, services):
        return {"deployments": [{"service": service, "receipt_status": "Yaroqli"} for service in services]}


def test_http_endpoint_accepts_only_approval_parameters_and_bearer_token():
    agent = Agent()
    server = ReleaseHTTPServer(("127.0.0.1", 0), agent)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    payload = {"candidate_id": "1" * 64, "change_reason": "SAF-1"}

    def request(data, auth=None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers.update(Authorization=f"Bearer {auth}")
        url = f"http://127.0.0.1:{server.server_port}/deploy"
        return urlopen(Request(url, data=json.dumps(data).encode(), headers=headers), timeout=3)

    try:
        with pytest.raises(HTTPError) as missing_auth:
            request(payload)
        assert missing_auth.value.code == 401
        with pytest.raises(HTTPError) as extra:
            request(payload | {"image_digest": "sha256:" + "b" * 64}, "signed-token")
        assert extra.value.code == 400
        with pytest.raises(HTTPError) as unauthorized:
            request(payload, "unauthorized")
        assert unauthorized.value.code == 403
        assert "host-only" not in unauthorized.value.read().decode()
        with request(payload, "signed-token") as response:
            assert json.load(response)["status"] == "succeeded"
        assert agent.requests == [("unauthorized", "1" * 64, "SAF-1"), ("signed-token", "1" * 64, "SAF-1")]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_signed_status_snapshot_is_service_scoped_and_read_only():
    agent = Agent()
    signing = SigningKey.generate()
    server = ReleaseHTTPServer(("127.0.0.1", 0), agent, admin_verify_key=signing.verify_key,
                               environment="test")
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    payload = {"services": ["ta-raw-ingest"]}
    grants = [{"role": "RELEASE_APPROVER", "environment": "test", "scope_type": "service",
               "scope_id": "ta-raw-ingest"}]
    token = issue_context(signing, environment="test", audience="release", route="/admin/status",
                          principal="reviewer", grants=grants, payload=payload)
    url = f"http://127.0.0.1:{server.server_port}/admin/status"
    try:
        with urlopen(Request(url, data=json.dumps(payload).encode(), headers={
            "Content-Type": "application/json", "X-Admin-Context": token,
        }), timeout=3) as response:
            result = json.load(response)
        assert result["deployments"][0]["service"] == "ta-raw-ingest"
        assert agent.requests == []
        bad = payload | {"services": ["other"]}
        wrong_scope = issue_context(signing, environment="test", audience="release", route="/admin/status",
                                    principal="reviewer", grants=grants, payload=bad)
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(url, data=json.dumps(bad).encode(), headers={
                "Content-Type": "application/json", "X-Admin-Context": wrong_scope,
            }), timeout=3)
        assert denied.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
