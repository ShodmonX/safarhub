import pytest
from nacl.signing import SigningKey
from socket import socket
from threading import Thread
from time import sleep
from urllib.request import Request, urlopen

from safarhub_contracts.internal_admin import issue_context, verify_context
from safarhub_contracts.internal_http import serve


def test_signed_context_is_bound_to_owner_route_and_payload():
    key = SigningKey.generate()
    body = {"evidence_ids": ["opaque-1"]}
    token = issue_context(
        key, environment="test", audience="catalog", route="/admin/reviews",
        principal="reviewer", grants=[{"role": "REVIEWER", "scope_type": "source", "scope_id": "s1"}],
        payload=body, now=100,
    )

    claims = verify_context(
        token, key.verify_key, environment="test", audience="catalog",
        route="/admin/reviews", payload=body, now=101,
    )
    assert claims["principal"] == "reviewer"
    assert claims["grants"][0]["scope_id"] == "s1"


def test_signed_context_rejects_payload_route_and_expiry_replay():
    key = SigningKey.generate()
    token = issue_context(
        key, environment="test", audience="raw", route="/admin/sources",
        principal="operator", grants=[], payload={"limit": 10}, now=100,
    )
    for kwargs in (
        {"route": "/admin/revoke", "payload": {"limit": 10}, "now": 101},
        {"route": "/admin/sources", "payload": {"limit": 11}, "now": 101},
        {"route": "/admin/sources", "payload": {"limit": 10}, "now": 131},
    ):
        with pytest.raises(ValueError):
            verify_context(token, key.verify_key, environment="test", audience="raw", **kwargs)


def test_owner_http_server_forwards_signed_context_header():
    with socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    seen = []
    thread = Thread(target=serve, args=(lambda path, payload, token: seen.append((path, token)) or {"ok": True},),
                    kwargs={"port": port}, daemon=True)
    thread.start()
    for _ in range(50):
        try:
            request = Request(f"http://127.0.0.1:{port}/admin/sources", data=b"{}", method="POST",
                              headers={"X-Admin-Context": "signed-owner-context"})
            with urlopen(request, timeout=1) as response:
                assert response.read() == b'{"ok": true}'
            break
        except OSError:
            sleep(0.02)
    else:
        pytest.fail("owner HTTP server did not start")
    assert seen == [("/admin/sources", "signed-owner-context")]
