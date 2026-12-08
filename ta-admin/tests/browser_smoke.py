from __future__ import annotations

import threading
import time
from datetime import date, timedelta

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from safarhub_admin.app import create_app
from safarhub_admin.grants import Grant
from safarhub_admin.owner_api import OwnerServiceError
from test_app import MemoryRepository


@pytest.fixture(scope="module")
def browser_app():
    repository = MemoryRepository()
    repository.grants = (
        Grant("REVIEWER", "test", "global", "*"),
        Grant("SOURCE_ADMIN", "test", "global", "*"),
        Grant("ROUTE_EDITOR", "test", "global", "*"),
    )
    source_id = "00000000-0000-0000-0000-000000000111"
    case_ref = "00000000-0000-0000-0000-000000000222"
    trip_date = (date.today() + timedelta(days=5)).isoformat()
    review_revision = {"current": 1, "stale_once": True, "superseded": False}

    def owner_call(_owner, route, payload, _principal):
        if route == "/admin/reviews":
            if payload.get("action") == "detail":
                result = {"case_ref": case_ref, "offer_index": 0,
                        "state": "SUPERSEDED" if review_revision["superseded"] else "OPEN",
                        "revision": review_revision["current"],
                        "current_consent": "active", "evidence_lineage": {"source_id": source_id,
                        "message_revision": 1, "authorization_revision": 1, "purposes": ["PUBLISH"]},
                        "parsed_offer": None, "decisions": []}
                if review_revision["superseded"]:
                    result["successor_cases"] = [
                        {"case_ref": "successor-case", "offer_index": 0, "revision": 2,
                         "edit_revision": 2, "current_consent": "active"},
                        {"case_ref": "successor-case", "offer_index": 1, "revision": 2,
                         "edit_revision": 2, "current_consent": "active"},
                    ]
                return result
            if payload.get("action") == "decide" and review_revision["stale_once"]:
                review_revision.update(current=2, stale_once=False, superseded=True)
                raise OwnerServiceError("stale", 412, {"current_revision": 2})
            if payload.get("action") == "decide":
                return {"case_ref": case_ref, "state": "RESOLVED", "revision": 3}
            if payload.get("action") == "public_preview":
                return {"status": "available", "trips": [{"origin": "Toshkent", "destination": "Samarqand",
                        "date": trip_date, "departure": "08:30", "seats": 2,
                        "schedule": "FEASIBLE"}]}
            return {"cases": [{"case_ref": case_ref, "offer_index": 0,
                                "reason": "UNRESOLVED_OFFER", "state": "OPEN", "revision": 1}]}
        if route == "/admin/catalog":
            return {"trips": [{"origin": "Toshkent", "destination": "Samarqand", "date": trip_date,
                               "time_kind": "DATE", "seats": 2, "expires_at": f"{trip_date}T12:00:00+00:00",
                               "evidence_id": "evidence-fixture", "offer_index": 0}]}
        if route == "/admin/sources":
            return {"sources": [{"source_label": "Synthetic group", "source_id": source_id,
                                  "subject_ref": "00000000-0000-0000-0000-000000000333", "revision": 1,
                                  "proof_reference": "Bor", "heartbeat": "synthetic", "last_matched_update": "synthetic",
                                  "event_count": "1", "last_update": "synthetic", "evidence_versions": "1",
                                  "ingest_status": "Faol", "active_grants": "Faol"}]}
        if route == "/admin/import/preview":
            return {"preview_id": "preview-fixture", "payload_hash": "a" * 64,
                    "counts": {"accepted": 1, "rejected": 0}}
        if route == "/admin/import/apply":
            return {"status": "applied"}
        if route == "/admin/revoke":
            return {"status": "revoked", "revision": 2}
        return {}

    app = create_app({"environment": "test", "testing": True, "owner_call": owner_call,
                      "health_probes": {}}, repository)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8099, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "browser fixture server did not start"
    yield trip_date
    server.should_exit = True
    thread.join(timeout=5)


def test_real_browser_login_filters_reviews_consents_keyboard_and_logout(browser_app):
    trip_date = browser_app
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.goto("http://127.0.0.1:8099/login")
        page.locator('input[name="username"]').fill("operator")
        page.locator('input[name="password"]').fill("correct horse battery staple")
        page.get_by_role("button", name="Kirish").click()
        page.wait_for_url("**/")
        page.get_by_label("Davr").select_option("30d")
        page.get_by_role("button", name="Yangilash").click()
        assert page.get_by_label("Davr").input_value() == "30d"

        page.get_by_role("link", name="Ko‘rik navbati").click()
        page.get_by_label("Holat").select_option("OPEN")
        page.get_by_role("button", name="Filtrlash").click()
        page.get_by_role("link", name="Tafsilot").click()
        assert page.get_by_text("Dalil kelib chiqishi").is_visible()
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement !== document.body")
        page.get_by_label("Sabab").fill("synthetic browser review")
        page.get_by_role("button", name="Qarorni saqlash").click()
        key_before = page.locator('input[name="idempotency_key"]').input_value()
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.get_by_role("button", name="Qoralamani joriy versiyaga bog‘lash").click()
        page.get_by_text("Tanlov bekor qilindi; qoralama saqlandi, qayta urinishingiz mumkin.").wait_for()
        assert not page.get_by_role("button", name="Qarorni saqlash").is_disabled()
        page.once("dialog", lambda dialog: dialog.accept("1"))
        page.get_by_role("button", name="Qoralamani joriy versiyaga bog‘lash").click()
        try:
            page.wait_for_function("Array.from(document.querySelectorAll('[role=status]')).some(el => el.textContent.includes('joriy versiya 2'))",
                                   timeout=3000)
        except Exception:
            raise AssertionError(f"draft rebind did not complete: {page.get_by_role('status').last.inner_text()}; {page_errors}")
        assert page.get_by_label("Sabab").input_value() == "synthetic browser review"
        assert "Qoralama saqlandi" in page.get_by_role("status").last.inner_text()
        assert page.locator('input[name="revision"]').input_value() == "2"
        assert page.locator('input[name="case_ref"]').input_value() == "successor-case"
        assert page.locator('input[name="offer_index"]').input_value() == "1"
        assert page.locator('input[name="idempotency_key"]').input_value() == key_before
        page.get_by_role("button", name="Qarorni saqlash").click()
        page.get_by_text("Qaror saqlandi.").wait_for(state="visible")
        page.get_by_label("Qayerdan").fill("Toshkent")
        page.get_by_label("Qayerga").fill("Samarqand")
        page.get_by_role("button", name="Ommaviy ko‘rinishni tekshirish").click()
        page.get_by_text(f"Toshkent → Samarqand · {trip_date} · 08:30 · 2 joy").wait_for(state="visible")

        page.get_by_role("link", name="Manbalar va rozilik").click()
        page.get_by_label("Ruxsatlar JSON").fill('[{"user_id": 321, "ai": false}]')
        page.get_by_label("Sabab").first.fill("synthetic browser consent")
        page.get_by_role("button", name="Quruq tekshiruv").click()
        page.get_by_role("button", name="Importni qo‘llash").click()
        page.get_by_text("Import qo‘llandi.").wait_for(state="visible")
        page.get_by_label("Sabab").last.fill("synthetic browser revoke")
        page.get_by_role("button", name="Rozilikni bekor qilish").click()
        page.get_by_text("Amal saqlandi.").wait_for(state="visible")

        page.get_by_role("button", name="Chiqish").click()
        page.wait_for_url("**/login")
        browser.close()
