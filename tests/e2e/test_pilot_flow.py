from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from uuid import uuid4

import pytest

from safarhub_contracts.internal_http import post, secret
from safarhub_raw_ingest.api import connect, dispatch
from safarhub_raw_ingest.source_permissions import grant, withdraw


def test_mtproto_message_is_searchable_then_edit_and_withdrawal_hide_old_evidence(monkeypatch):
    chat = -99009900101
    actor = uuid4().int % 10**12 + 1
    monkeypatch.setenv("TELEGRAM_GROUP_CHAT_IDS", str(chat))
    monkeypatch.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "synthetic-pilot-fixture")
    monkeypatch.delenv("TELEGRAM_AI_PERMISSION_REF", raising=False)
    header = f"Bearer {secret('telegram_ingest_token')}"
    evidence_header = f"Bearer {secret('catalog_token')}"
    authored = datetime.now(timezone.utc)
    day = (authored + timedelta(days=5)).date().isoformat()
    data = {"chat_id": chat, "user_id": actor, "message_id": actor, "edit_revision": 0,
            "authored_at": authored.isoformat(), "text": f"Toshkent → Buxoro, {day} ertalab, 2 ta joy"}
    path = "/mtproto/message"

    def send(message):
        return post("http://raw-api:8080", path, message, secret("telegram_ingest_token"))

    assert send(data)["reference"] is None
    assert send({**data, "chat_id": chat - 1})["reference"] is None
    with pytest.raises(PermissionError):
        dispatch(path, data, evidence_header)

    with connect() as db:
        with pytest.raises(PermissionError):
            grant(db, chat, actor, ai_allowed=True)
        grant(db, chat, actor)

    reply = send(data)
    assert reply["reference"]
    assert send(data) == reply
    query = {"origin": "Toshkent", "destination": "Buxoro", "date": day}

    def get_trips():
        return post("http://catalog-api:8080", "/search", query, secret("catalog_search_token"))["trips"]

    def wait_for_seats(num):
        end = monotonic() + 12
        while monotonic() < end:
            trips = get_trips()
            if len(trips) == 1 and trips[0]["seats"] == num:
                return trips[0]
            sleep(0.2)
        pytest.fail(f"Catalog did not reach {num} seats")

    try:
        trip = wait_for_seats(2)
        assert trip["time_kind"] == "PERIOD"
        assert "subject_ref" not in trip
        ids = {"ids": [reply["reference"]]}
        assert dispatch("/allowed", ids, evidence_header)["ids"] == ids["ids"]
        with monkeypatch.context() as removed:
            removed.delenv("TELEGRAM_GROUP_CHAT_IDS")
            assert dispatch("/allowed", ids, evidence_header)["ids"] == []
        with monkeypatch.context() as rotated:
            rotated.setenv("TELEGRAM_SOURCE_PERMISSION_REF", "new-proof")
            assert dispatch("/evidence", ids, evidence_header)["evidence"] is None
        edited = send({**data, "edit_revision": int(authored.timestamp()) + 1,
                       "text": data["text"].replace("2 ta", "3 ta")})
        assert edited["reference"] != reply["reference"]
        assert dispatch("/allowed", ids, evidence_header)["ids"] == []
        wait_for_seats(3)
        with monkeypatch.context() as ai:
            ai.setenv("TELEGRAM_AI_PERMISSION_REF", "synthetic-ai-scope")
            with connect() as db:
                grant(db, chat, actor, ai_allowed=True)
            assert not dispatch("/evidence", {"ids": [edited["reference"]]}, evidence_header)["evidence"]["ai_allowed"]
            later = dispatch(path, {**data, "edit_revision": int(authored.timestamp()) + 2}, header)
            latest = {"ids": [later["reference"]]}
            assert dispatch("/evidence", latest, evidence_header)["evidence"]["ai_allowed"]
            ai.setenv("TELEGRAM_AI_PERMISSION_REF", "replacement-ai-scope")
            assert not dispatch("/evidence", latest, evidence_header)["evidence"]["ai_allowed"]
    finally:
        with connect() as db:
            withdraw(db, chat, actor)
    assert send(data)["reference"] is None
    assert not get_trips()
