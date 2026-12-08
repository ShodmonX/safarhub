from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from uuid import UUID, uuid4
from datetime import UTC
from psycopg.types.json import Jsonb

import psycopg
import pytest
from safarhub_contracts.internal_http import ServiceError
from safarhub_catalog import admin, admin_api, runtime
from safarhub_catalog.catalog import add_place, recheck_policy_outbox, search, set_route_policy, withdraw


@pytest.fixture
def database():
    with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                        password=Path("/run/secrets/catalog_app").read_text()) as connection:
        try:
            yield connection
        finally:
            connection.rollback()


def reviewer(source):
    return {"environment": "test", "principal": "reviewer", "grants": [
        {"role": "REVIEWER", "environment": "test", "scope_type": "source", "scope_id": str(source)}
    ]}


def test_review_list_only_returns_cases_for_current_source_scope(database, monkeypatch):
    first, hidden, source, other = uuid4(), uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason) VALUES "
                     "(%s,0,'UNRESOLVED_OFFER'),(%s,0,'UNRESOLVED_OFFER')", (first, hidden))
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda path, ids: {"evidence": [
        {"id": str(first), "source_id": str(source), "subject_ref": str(uuid4())},
        {"id": str(hidden), "source_id": str(other), "subject_ref": str(uuid4())},
    ]})
    # The raw owner supplies current-gate metadata only for active evidence; the mismatched
    # source entry is still filtered by the signed reviewer scope.
    response = admin_api.dispatch(database, "/admin/reviews", {}, "verified-by-test")
    assert [row["case_ref"] for row in response["cases"]] == [str(first)]


def test_scoped_review_list_batches_past_denied_first_page(database, monkeypatch):
    source, other = uuid4(), uuid4()
    ids = [UUID(int=value) for value in range(1, 252)]
    with database.cursor() as cursor:
        cursor.executemany("INSERT INTO review_cases(evidence_id,offer_index,reason) "
                           "VALUES (%s,0,'UNRESOLVED_OFFER')", [(value,) for value in ids])
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda path, refs: {"evidence": [
        {"id": str(ref), "source_id": str(other if str(ref) != str(ids[-1]) else source)}
        for ref in refs
    ]})

    response = admin_api.dispatch(database, "/admin/reviews", {}, "verified-by-test")

    assert [row["case_ref"] for row in response["cases"]] == [str(ids[-1])]


def test_review_decision_revalidates_edit_and_keeps_case_open(database, monkeypatch):
    evidence_id, source, subject, other = uuid4(), uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason) VALUES (%s,0,'UNRESOLVED_OFFER')",
                     (evidence_id,))
    original = {"id": str(evidence_id), "scope": str(source), "subject_ref": str(subject),
                "message_id": "m-1", "edit_revision": 0, "authorization_revision": 3,
                "text": "A B", "authored_at": "2026-11-20T08:00:00+00:00",
                "received_at": "2026-11-20T08:00:01+00:00", "timezone": "UTC"}
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    calls = {"evidence": 0}
    def raw_request(path, ids):
        if path == "/evidence":
            calls["evidence"] += 1
            return {"evidence": original if calls["evidence"] == 1 else {**original, "edit_revision": 1}}
        return {"evidence": [original]}
    monkeypatch.setattr(runtime, "raw_request", raw_request)
    payload = {"action": "decide", "case_ref": str(evidence_id), "offer_index": "0",
               "revision": "1", "state": "REJECTED", "reason": "duplicate advert",
               "if_match": '"1"', "idempotency_key": "decision-1"}
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/reviews", payload, "verified-by-test")
    assert error.value.code == "stale"
    assert database.execute("SELECT state,revision FROM review_cases WHERE evidence_id=%s",
                            (evidence_id,)).fetchone() == ("OPEN", 1)
    assert database.execute("SELECT count(*) FROM review_decisions WHERE evidence_id=%s",
                            (evidence_id,)).fetchone() == (0,)


def test_withdrawn_case_remains_as_tombstone_but_decision_is_stale(database, monkeypatch):
    evidence_id, source, subject = uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason,source_id,subject_ref) "
                     "VALUES (%s,0,'UNRESOLVED_OFFER',%s,%s)", (evidence_id, source, subject))
    withdraw(database, evidence_id)
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": None})
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/reviews", {
            "action": "decide", "case_ref": str(evidence_id), "offer_index": "0", "revision": "1",
            "state": "REJECTED", "reason": "withdrawn by member", "if_match": '"1"',
            "idempotency_key": "decision-2",
        }, "verified-by-test")
    assert error.value.code == "stale"
    assert database.execute("SELECT state,revision FROM review_cases WHERE evidence_id=%s",
                            (evidence_id,)).fetchone() == ("OPEN", 1)


def test_unknown_and_out_of_scope_case_selection_is_not_found(database, monkeypatch):
    evidence_id, source, other_source = uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason,source_id) "
                     "VALUES (%s,0,'UNRESOLVED_OFFER',%s)", (evidence_id, other_source))
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": {
        "id": str(evidence_id), "scope": str(other_source),
    }})
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/reviews", {
            "action": "decide", "case_ref": str(evidence_id), "offer_index": "0", "revision": "1",
            "state": "REJECTED", "reason": "out-of-scope test", "if_match": '"1"',
            "idempotency_key": "hidden-case",
        }, "verified-by-test")
    assert error.value.status == 404


def test_detail_action_requires_valid_case_reference_and_offer_index(database, monkeypatch):
    source = uuid4()
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    for payload in ({"action": "detail"}, {"action": "detail", "case_ref": "not-a-uuid", "offer_index": "0"},
                    {"action": "detail", "case_ref": str(uuid4()), "offer_index": "-1"}):
        with pytest.raises(ServiceError) as error:
            admin_api.dispatch(database, "/admin/reviews", payload, "verified-by-test")
        assert error.value.status == 400


def test_review_detail_projects_lineage_and_opaque_decision_history(database, monkeypatch):
    evidence_id, source, subject = uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason,source_id,subject_ref,message_id,edit_revision,parsed_candidate) "
                     "VALUES (%s,0,'UNRESOLVED_OFFER',%s,%s,'telegram-message-99',4,%s)",
                     (evidence_id, source, subject, Jsonb({"origin": "Toshkent", "destination": None,
                         "time_kind": "EXACT", "service_day": "2026-11-20",
                             "departure_start": "2026-11-20T08:30:00+00:00",
                             "departure_end": "2026-11-20T08:30:00+00:00",
                         "period": None, "time_candidates": [], "time_confidence": "EXPLICIT", "seats": 2})))
    database.execute("INSERT INTO review_decisions(decision_id,evidence_id,offer_index,revision,actor,reason) "
                     "VALUES (%s,%s,0,2,'operator@example.test','corrected route')", (uuid4(), evidence_id))
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": [{
        "id": str(evidence_id), "source_id": str(source), "subject_ref": str(subject),
        "message_id": "telegram-message-99", "edit_revision": 4,
        "authorization_revision": 6, "authored_at": "2026-11-20T08:00:00+00:00",
        "received_at": "2026-11-20T08:00:01+00:00", "purposes": ["COLLECT", "PUBLISH"],
        "effective_at": "2026-11-20T07:00:00+00:00", "expires_at": None,
    }]})

    result = admin_api.dispatch(database, "/admin/reviews",
                               {"action": "detail", "case_ref": str(evidence_id), "offer_index": 0},
                               "verified-by-test")

    assert result["current_consent"] == "active"
    assert result["evidence_lineage"]["message_revision"] == 4
    assert result["evidence_lineage"]["purposes"] == ["COLLECT", "PUBLISH"]
    assert result["parsed_offer"]["origin"] == "Toshkent"
    assert result["parsed_offer"]["time_kind"] == "EXACT"
    assert "when" not in json.dumps(result)
    assert "message_id" not in result and "subject_ref" not in result
    assert result["decisions"][0]["actor_ref"].startswith("catalog:actor:v1:")
    assert "operator@example.test" not in json.dumps(result)


def test_historical_parsed_offer_is_typed_and_unknown_places_are_withheld(database):
    safe = admin_api._safe_parsed_offer(database, {
        "origin": "invented arbitrary text", "destination": "another raw string",
        "time_kind": {"legacy": "mapping"}, "service_day": ["not-a-date"], "period": [],
        "seats": 999, "unrecognized": "must not pass",
    })
    assert safe == {"origin": None, "destination": None, "service_day": None,
                    "time_kind": "UNKNOWN", "departure_start": None,
                    "departure_end": None, "period": None, "seats": None}


def test_withdrawn_review_detail_keeps_scoped_tombstone_without_offer(database, monkeypatch):
    evidence_id, source, subject = uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason,source_id,subject_ref,message_id,edit_revision,parsed_candidate) "
                     "VALUES (%s,0,'UNRESOLVED_OFFER',%s,%s,'withdrawn-message',2,%s)",
                     (evidence_id, source, subject, Jsonb({"origin": "must not leak"})))
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": []})

    result = admin_api.dispatch(database, "/admin/reviews",
                               {"action": "detail", "case_ref": str(evidence_id), "offer_index": 0},
                               "verified-by-test")

    assert result["current_consent"] == "withdrawn_or_unavailable"
    assert result["evidence_lineage"]["message_revision"] == 2
    assert result["parsed_offer"] is None
    assert "parsed_candidate" not in result and "must not leak" not in json.dumps(result)


def test_superseded_review_detail_offers_only_active_scoped_open_successor(database, monkeypatch):
    old_id, new_id, source, subject = uuid4(), uuid4(), uuid4(), uuid4()
    current_origin = f"Current {uuid4().hex[:8]}"
    add_place(database, current_origin)
    database.execute("""INSERT INTO review_cases
        (evidence_id,offer_index,reason,source_id,subject_ref,message_id,edit_revision,state,parsed_candidate)
        VALUES (%s,0,'SUPERSEDED_BY_EDIT',%s,%s,'same-message',1,'SUPERSEDED',%s),
               (%s,0,'UNRESOLVED_OFFER',%s,%s,'same-message',2,'OPEN',%s),
               (%s,1,'UNRESOLVED_OFFER',%s,%s,'same-message',2,'OPEN',%s)""",
        (old_id, source, subject, Jsonb({"origin": "old candidate"}), new_id, source, subject,
         Jsonb({"origin": current_origin, "time_kind": "UNKNOWN"}), new_id, source, subject,
         Jsonb({"origin": "second candidate", "time_kind": "UNKNOWN"})))
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda path, refs: {"evidence": [
        {"id": str(new_id), "source_id": str(source), "purposes": ["COLLECT", "PUBLISH"]}
    ] if str(new_id) in refs else []})

    result = admin_api.dispatch(database, "/admin/reviews", {
        "action": "detail", "case_ref": str(old_id), "offer_index": 0,
    }, "verified-by-test")

    assert result["current_consent"] == "withdrawn_or_unavailable"
    assert result["parsed_offer"] is None
    assert "old candidate" not in json.dumps(result)
    assert [case["offer_index"] for case in result["successor_cases"]] == [0, 1]
    assert all(case["case_ref"] == str(new_id) and case["current_consent"] == "active"
               for case in result["successor_cases"])
    assert result["successor_cases"][0]["parsed_offer"]["origin"] == current_origin
    assert result["successor_cases"][1]["parsed_offer"]["origin"] is None


def test_review_decision_uses_cas_and_idempotent_replay(database, monkeypatch):
    evidence_id, source, subject = uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason) VALUES (%s,0,'UNRESOLVED_OFFER')",
                     (evidence_id,))
    evidence = {"id": str(evidence_id), "scope": str(source), "subject_ref": str(subject),
                "message_id": "m-2", "edit_revision": 4, "authorization_revision": 8,
                "text": "synthetic evidence", "authored_at": "2026-11-20T08:00:00+00:00",
                "received_at": "2026-11-20T08:00:01+00:00", "timezone": "UTC"}
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": evidence})
    payload = {"action": "decide", "case_ref": str(evidence_id), "offer_index": "0",
               "revision": "1", "state": "REJECTED", "reason": "duplicate advert",
               "if_match": '"1"', "idempotency_key": "decision-replay"}

    first = admin_api.dispatch(database, "/admin/reviews", payload, "verified-by-test")
    replay = admin_api.dispatch(database, "/admin/reviews", payload, "verified-by-test")

    assert first == replay == {"case_ref": str(evidence_id), "state": "REJECTED", "revision": 2}
    assert database.execute("SELECT revision FROM review_cases WHERE evidence_id=%s",
                            (evidence_id,)).fetchone() == (2,)
    assert database.execute("SELECT count(*) FROM review_decisions WHERE evidence_id=%s",
                            (evidence_id,)).fetchone() == (1,)


def test_resolved_ambiguous_case_appears_in_canonical_public_search(database, monkeypatch):
    evidence_id, source, subject, other = uuid4(), uuid4(), uuid4(), uuid4()
    suffix = uuid4().hex[:8]
    origin, destination = f"Review Origin {suffix}", f"Review Destination {suffix}"
    add_place(database, origin)
    add_place(database, destination)
    set_route_policy(database, origin, destination, 40, 100, 15, environment="test")
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason,source_id,subject_ref) "
                     "VALUES (%s,0,'UNRESOLVED_OFFER',%s,%s)", (evidence_id, source, subject))
    evidence = {"id": str(evidence_id), "scope": str(source), "subject_ref": str(subject),
                "message_id": "ambiguous-1", "edit_revision": 0, "authorization_revision": 1,
                "text": "unresolved synthetic trip", "authored_at": "2026-11-20T08:00:00+00:00",
                "received_at": "2026-11-20T08:00:01+00:00", "timezone": "UTC"}
    monkeypatch.setattr(admin_api, "_context", lambda *_: reviewer(source))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": evidence})

    target_day = datetime.now(timezone.utc).date() + timedelta(days=3)
    result = admin_api.dispatch(database, "/admin/reviews", {
        "action": "decide", "case_ref": str(evidence_id), "offer_index": "0", "revision": "1",
        "state": "RESOLVED", "reason": "verified origin and destination",
        "origin": origin, "destination": destination, "when": f"{target_day.isoformat()} 08:30", "seats": "2",
        "if_match": '"1"', "idempotency_key": f"resolve-{suffix}",
    }, "verified-by-test")
    database.execute("""INSERT INTO observations(evidence_id,offer_index,trip_id,subject_ref,origin,destination,
        time_kind,confidence,service_day,seats,authored_at,expires_at)
        SELECT %s,0,trip_id,subject_ref,origin,destination,time_kind,confidence,service_day,1,
               authored_at-interval '1 hour',expires_at FROM observations WHERE evidence_id=%s""",
        (uuid4(), evidence_id))
    trips = search(database, origin, destination, now=datetime.now(timezone.utc),
                   allowed=lambda references: set(references), service_day=target_day.isoformat())

    assert result["state"] == "RESOLVED"
    assert len(trips) == 1
    assert trips[0]["seats"] == 2
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/reviews", {
            "action": "decide", "case_ref": str(evidence_id), "offer_index": "0", "revision": "2",
            "state": "REJECTED", "reason": "attempt to override a terminal review",
            "if_match": '"2"', "idempotency_key": f"terminal-correction-{suffix}",
        }, "verified-by-test")
    assert error.value.code == "conflict"
    assert search(database, origin, destination, now=datetime.now(timezone.utc),
                  allowed=lambda references: set(references), service_day=target_day.isoformat()) == trips

    monkeypatch.setattr(runtime, "allowed", lambda references: set(references))
    selected = []
    def current_winner(_path, ids):
        selected.extend(ids)
        return {"evidence": [{"id": str(ref), "source_id": str(source)}
                             for ref in ids if str(ref) == str(evidence_id)]}
    monkeypatch.setattr(runtime, "raw_request", current_winner)
    preview = admin_api.dispatch(database, "/admin/reviews", {
        "action": "public_preview", "origin": origin, "destination": destination,
        "date": target_day.isoformat(),
    }, "verified-by-test")
    assert preview["status"] == "available" and preview["trips"]
    assert "identity" not in preview["trips"][0] and "evidence_id" not in preview["trips"][0]
    assert set(selected) == {str(evidence_id)}

    monkeypatch.setattr(runtime, "raw_request", lambda _path, ids: {"evidence": [
        {"id": str(ref), "source_id": str(other)} for ref in ids
    ]})
    withheld = admin_api.dispatch(database, "/admin/reviews", {
        "action": "public_preview", "origin": origin, "destination": destination,
        "date": target_day.isoformat(),
    }, "verified-by-test")
    assert withheld["status"] == "withheld" and withheld["trips"] == []


def test_route_policy_update_creates_recheck_outbox(database):
    suffix = uuid4().hex[:8]
    origin, destination = f"City X {suffix}", f"City Y {suffix}"
    try:
        add_place(database, origin)
        add_place(database, destination)
        result = set_route_policy(database, origin, destination, 40, 90, 10, environment="test")
        evidence_id, subject_ref, trip_id = uuid4(), uuid4(), uuid4()
        origin_id, destination_id = admin_api.resolve_place(database, origin), admin_api.resolve_place(database, destination)
        database.execute("INSERT INTO subjects(subject_ref,state) VALUES (%s,'VERIFIED')", (subject_ref,))
        database.execute("""
            INSERT INTO observations(evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,
              confidence,service_day,departure_start,departure_end,seats,authored_at,expires_at)
            VALUES (%s,0,%s,%s,%s,%s,'EXACT','HIGH','2026-11-25',
              '2026-11-25T08:00:00Z','2026-11-25T08:20:00Z',2,'2026-11-22T08:00:00Z',now()+interval '1 day')
        """, (evidence_id, trip_id, subject_ref, origin_id, destination_id))
        assert database.execute("SELECT status FROM route_policy_outbox WHERE event_id=%s",
                                (result["event_id"],)).fetchone() == ("PENDING",)
        assert recheck_policy_outbox(database, lambda ids: set(ids)) >= 1
        status, assessment = database.execute("SELECT status,assessment FROM route_policy_outbox WHERE event_id=%s",
                                              (result["event_id"],)).fetchone()
        assert status == "COMPLETE"
        assert assessment["processed"] == 1 and assessment["feasible"] == 1
        assert search(database, origin, destination, now=datetime.now(timezone.utc),
                      allowed=lambda ids: ids, strict=True)
        with pytest.raises(ValueError, match="invalid_route_bounds"):
            set_route_policy(database, origin, destination, 0, 90, 10, environment="test")
    finally:
        database.rollback()


def test_strict_search_preserves_legacy_policy_without_recheck_outbox(database):
    suffix = uuid4().hex[:8]
    origin, destination = f"Legacy Origin {suffix}", f"Legacy Destination {suffix}"
    add_place(database, origin)
    add_place(database, destination)
    origin_id, destination_id = admin_api.resolve_place(database, origin), admin_api.resolve_place(database, destination)
    evidence_id, subject_ref, trip_id = uuid4(), uuid4(), uuid4()
    database.execute("INSERT INTO route_policies VALUES (%s,%s,30,90,10,7)", (origin_id, destination_id))
    database.execute("INSERT INTO subjects(subject_ref,state) VALUES (%s,'VERIFIED')", (subject_ref,))
    database.execute("""
        INSERT INTO observations(evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,
          confidence,service_day,departure_start,departure_end,seats,authored_at,expires_at)
        VALUES (%s,0,%s,%s,%s,%s,'EXACT','HIGH','2026-11-25',
          '2026-11-25T08:00:00Z','2026-11-25T08:20:00Z',2,'2026-11-22T08:00:00Z',now()+interval '1 day')
    """, (evidence_id, trip_id, subject_ref, origin_id, destination_id))

    result = search(database, origin, destination, now=datetime.now(timezone.utc),
                    allowed=lambda refs: refs, strict=True)

    assert len(result) == 1
    assert database.execute("SELECT count(*) FROM route_policy_outbox WHERE origin=%s AND destination=%s",
                            (origin_id, destination_id)).fetchone() == (0,)


def test_global_route_editor_adds_alias_idempotently_and_sees_conflict(database, monkeypatch):
    claims = {"environment": "test", "principal": "route-admin", "grants": [
        {"role": "ROUTE_EDITOR", "environment": "test", "scope_type": "global", "scope_id": "*"}
    ]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    suffix = uuid4().hex[:8]
    database.execute("SELECT 1")
    payload = {"action": "alias", "name": f"Place One {suffix}", "alias": f"Shared {suffix}",
               "reason": "approved place name", "if_match": '"0"', "idempotency_key": f"place-{suffix}"}
    first = admin_api.dispatch(database, "/admin/routes", payload, "verified-by-test")
    replay = admin_api.dispatch(database, "/admin/routes", payload, "verified-by-test")
    assert first == replay
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/routes", {
            **payload, "name": f"Place Two {suffix}", "idempotency_key": f"place-other-{suffix}",
        }, "verified-by-test")
    assert error.value.code == "conflict"

    chosen = add_place(database, f"Chosen {suffix}")
    rejected = add_place(database, f"Other {suffix}")
    conflict_alias = f"conflict {suffix}"
    from safarhub_catalog.dedup import normalized
    database.execute("INSERT INTO place_aliases(alias,place_id) VALUES (%s,%s),(%s,%s)",
                     (normalized(conflict_alias), chosen, normalized(conflict_alias), rejected))
    listing = admin_api.dispatch(database, "/admin/routes", {}, "verified-by-test")
    conflict = next(row for row in listing["alias_conflicts"] if row["alias"] == normalized(conflict_alias))
    assert {candidate["name"]: candidate["place_id"] for candidate in conflict["candidates"]} == {
        f"Chosen {suffix}": str(chosen), f"Other {suffix}": str(rejected)}
    repair = {"action": "alias_repair", "place_id": str(chosen), "alias": conflict_alias,
              "reason": "operator resolved duplicate alias", "if_match": f'"{conflict["mapping_hash"]}"',
              "idempotency_key": f"repair-{suffix}"}
    stale_repair = {**repair, "idempotency_key": f"stale-repair-{suffix}", "if_match": '"stale"'}
    with pytest.raises(ServiceError) as stale:
        admin_api.dispatch(database, "/admin/routes", stale_repair, "verified-by-test")
    assert stale.value.status == 412
    repaired = admin_api.dispatch(database, "/admin/routes", repair, "verified-by-test")
    assert admin_api.dispatch(database, "/admin/routes", repair, "verified-by-test") == repaired
    assert repaired["repaired"] is True
    assert admin_api.resolve_place(database, conflict_alias) == chosen

def test_route_update_replays_exact_request_and_conflicts_on_key_reuse(database, monkeypatch):
    suffix = uuid4().hex[:8]
    origin, destination = f"Route Idem Origin {suffix}", f"Route Idem Destination {suffix}"
    add_place(database, origin)
    add_place(database, destination)
    first, last = admin_api.resolve_place(database, origin), admin_api.resolve_place(database, destination)
    claims = {"environment": "test", "principal": "route-admin", "grants": [{
        "role": "ROUTE_EDITOR", "environment": "test", "scope_type": "route",
        "scope_id": f"{first}:{last}",
    }]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(admin_api, "_active_route_trips", lambda *_: 0)
    payload = {"action": "update", "origin": origin, "destination": destination,
               "minimum_minutes": "30", "maximum_minutes": "90", "buffer_minutes": "10",
               "reason": "approved schedule", "if_match": '"0"', "idempotency_key": f"route-{suffix}"}

    first_result = admin_api.dispatch(database, "/admin/routes", payload, "verified-by-test")
    replay = admin_api.dispatch(database, "/admin/routes", payload, "verified-by-test")
    with pytest.raises(ServiceError) as error:
        admin_api.dispatch(database, "/admin/routes", {**payload, "maximum_minutes": "100"},
                           "verified-by-test")

    assert replay == first_result
    assert error.value.status == 409
    assert database.execute("SELECT revision FROM route_policies WHERE origin=%s AND destination=%s",
                            (first, last)).fetchone() == (1,)


def test_concurrent_route_updates_with_same_version_have_one_winner(database, monkeypatch):
    suffix = uuid4().hex[:8]
    origin, destination = f"Route Race Origin {suffix}", f"Route Race Destination {suffix}"
    add_place(database, origin)
    add_place(database, destination)
    first, last = admin_api.resolve_place(database, origin), admin_api.resolve_place(database, destination)
    claims = {"environment": "test", "principal": "route-admin", "grants": [{
        "role": "ROUTE_EDITOR", "environment": "test", "scope_type": "route",
        "scope_id": f"{first}:{last}",
    }]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(admin_api, "_active_route_trips", lambda *_: 0)
    database.commit()
    payloads = [{"action": "update", "origin": origin, "destination": destination,
                 "minimum_minutes": str(minimum), "maximum_minutes": str(minimum + 30),
                 "buffer_minutes": "10", "reason": "approved schedule",
                 "if_match": '"0"', "idempotency_key": f"route-race-{suffix}-{minimum}"}
                for minimum in (30, 40)]

    def update(payload):
        with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                             password=Path("/run/secrets/catalog_app").read_text()) as connection:
            try:
                return admin_api.dispatch(connection, "/admin/routes", payload, "verified-by-test")
            except ServiceError as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(update, payloads))

    assert sum(isinstance(result, dict) for result in results) == 1
    assert results.count("stale") == 1
    assert database.execute("SELECT revision FROM route_policies WHERE origin=%s AND destination=%s",
                            (first, last)).fetchone() == (1,)


def test_route_list_scans_past_denied_candidates_with_composite_cursor(database, monkeypatch):
    origin_ids = [UUID(int=value) for value in range(1, 252)]
    destination_ids = [UUID(int=1000 + value) for value in range(1, 252)]
    with database.cursor() as cursor:
        cursor.executemany("INSERT INTO places(id,name,name_key) VALUES (%s,%s,%s)", [
            (place_id, f"Synthetic {place_id}", f"synthetic {place_id}")
            for place_id in origin_ids + destination_ids
        ])
        cursor.executemany("INSERT INTO route_policies(origin,destination,min_minutes,max_minutes,"
                           "buffer_minutes,revision) VALUES (%s,%s,30,90,10,1)", [
            (origin, destination) for origin, destination in zip(origin_ids, destination_ids)
        ])
    visible_origin, visible_destination = origin_ids[-1], destination_ids[-1]
    claims = {"environment": "test", "principal": "route-admin", "grants": [{
        "role": "ROUTE_EDITOR", "environment": "test", "scope_type": "route",
        "scope_id": f"{visible_origin}:{visible_destination}",
    }]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(admin_api, "_route_impact", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("route list must not rescan observation impact")))

    result = admin_api.dispatch(database, "/admin/routes", {}, "verified-by-test")

    assert result["routes"] == [{
        "origin": f"Synthetic {visible_origin}", "destination": f"Synthetic {visible_destination}",
        "minimum_minutes": 30, "maximum_minutes": 90, "buffer_minutes": 10,
        "revision": 1, "status": "COMPLETE", "effective_at": None,
        "provenance_actor": "legacy", "provenance_reason": "legacy",
        "direct_impact": None, "reposition_impact": None, "recheck_assessment": {},
        "mode": "PERMISSIVE",
    }]
    assert result["next_cursor"] is None


def test_route_impact_counts_only_active_direct_and_same_subject_timed_pairs(database, monkeypatch):
    from datetime import date, timedelta
    from safarhub_catalog import admin_api

    suffix = uuid4().hex
    names = [f"Load A {suffix}", f"Load R0 {suffix}", f"Load R1 {suffix}", f"Load B {suffix}"]
    first_origin, route_origin, route_destination, last_destination = [add_place(database, name) for name in names]
    database.execute("INSERT INTO route_policies VALUES (%s,%s,30,30,0,1),(%s,%s,20,20,0,1)",
                     (first_origin, route_origin, route_origin, route_destination))
    service_day = date.today() + timedelta(days=1)
    base = datetime.combine(service_day, datetime.min.time(), tzinfo=UTC)
    subject = uuid4()
    observations = [
        (uuid4(), uuid4(), subject, first_origin, route_origin, base.replace(hour=8), base.replace(hour=8, minute=20)),
        (uuid4(), uuid4(), subject, route_destination, last_destination, base.replace(hour=10), base.replace(hour=10, minute=30)),
        (uuid4(), uuid4(), uuid4(), route_destination, last_destination, base.replace(hour=10), base.replace(hour=10, minute=30)),
        (uuid4(), uuid4(), subject, route_origin, last_destination, base.replace(hour=12), base.replace(hour=12, minute=30)),
        (uuid4(), uuid4(), subject, route_origin, route_destination, base.replace(hour=13), base.replace(hour=13, minute=30)),
        (uuid4(), uuid4(), subject, route_destination, last_destination, base.replace(hour=10), base.replace(hour=10, minute=30)),
    ]
    database.execute("INSERT INTO subjects(subject_ref,state) VALUES (%s,'VERIFIED'),(%s,'UNVERIFIED')",
                     (subject, observations[2][2]))
    with database.cursor() as cursor:
        cursor.executemany("""INSERT INTO observations
            (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,
             service_day,departure_start,departure_end,period,seats,authored_at,expires_at)
            VALUES (%s,0,%s,%s,%s,%s,'EXACT','EXPLICIT',%s,%s,%s,NULL,2,now(),now()+interval '2 days')""",
            [(evidence, trip, owner, origin, destination, service_day, start, end)
             for evidence, trip, owner, origin, destination, start, end in observations])
    active_ids = {str(row[0]) for row in observations if row[0] != observations[-1][0]}
    monkeypatch.setattr(runtime, "raw_request", lambda path, ids: {"evidence": [
        {"id": evidence_id} for evidence_id in ids if evidence_id in active_ids
    ]})

    result = admin_api._route_impact(database, route_origin, route_destination,
                                     proposed_bounds=(120, 120, 0))

    assert result == {"affected_active_trips": 1, "direct_impact": 0,
                      "reposition_impact": 1, "complete": True}


def test_route_preview_uses_catalog_ordering_across_midnight(database, monkeypatch):
    from datetime import date, timedelta

    suffix = uuid4().hex[:8]
    origin, destination, peer = [add_place(database, f"Preview {suffix} {i}") for i in range(3)]
    database.execute("INSERT INTO route_policies VALUES (%s,%s,20,20,0,1)", (origin, destination))
    subject = uuid4()
    database.execute("INSERT INTO subjects(subject_ref,state) VALUES (%s,'VERIFIED')", (subject,))
    day = date.today() + timedelta(days=1)
    first_id, later_id = uuid4(), uuid4()
    first_trip, later_trip = uuid4(), uuid4()
    first_start = datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(hour=23, minute=20)
    later_start = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=UTC).replace(hour=0, minute=10)
    database.execute("""INSERT INTO observations
        (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,service_day,
         departure_start,departure_end,seats,authored_at,expires_at)
        VALUES (%s,0,%s,%s,%s,%s,'EXACT','HIGH',%s,%s,%s,2,now(),now()+interval '2 days'),
               (%s,0,%s,%s,%s,%s,'EXACT','HIGH',%s,%s,%s,2,now(),now()+interval '2 days')""",
        (first_id, first_trip, subject, origin, destination, day, first_start, first_start + timedelta(minutes=10),
         later_id, later_trip, subject, destination, peer, day + timedelta(days=1), later_start,
         later_start + timedelta(minutes=10)))
    monkeypatch.setattr(runtime, "raw_request", lambda _path, ids: {"evidence": [{"id": item} for item in ids]})
    monkeypatch.setattr(admin_api, "ROUTE_IMPACT_SCAN_LIMIT", 100)

    no_change = admin_api._route_impact(database, origin, destination, proposed_bounds=(20, 20, 0))
    changed = admin_api._route_impact(database, origin, destination, proposed_bounds=(60, 60, 0))

    assert no_change["affected_active_trips"] == 1
    assert no_change["direct_impact"] == no_change["reposition_impact"] == 0
    assert changed["direct_impact"] == 1
    assert changed["reposition_impact"] == 0
    assert changed["complete"] is True


def test_route_preview_counts_new_reposition_policy_and_marks_bounded_scan(database, monkeypatch):
    from datetime import date, timedelta

    suffix = uuid4().hex[:8]
    prior_origin, origin, destination, later_destination = [
        add_place(database, f"Reposition {suffix} {i}") for i in range(4)]
    database.execute("INSERT INTO route_policies VALUES (%s,%s,30,30,0,1)", (prior_origin, origin))
    subject = uuid4()
    database.execute("INSERT INTO subjects(subject_ref,state) VALUES (%s,'VERIFIED')", (subject,))
    day = date.today() + timedelta(days=1)
    first_id, later_id = uuid4(), uuid4()
    first_trip, later_trip = uuid4(), uuid4()
    first_start = datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(hour=23)
    later_start = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=UTC).replace(hour=1)
    database.execute("""INSERT INTO observations
        (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,service_day,
         departure_start,departure_end,seats,authored_at,expires_at)
        VALUES (%s,0,%s,%s,%s,%s,'EXACT','HIGH',%s,%s,%s,2,now(),now()+interval '2 days'),
               (%s,0,%s,%s,%s,%s,'EXACT','HIGH',%s,%s,%s,2,now(),now()+interval '2 days')""",
        (first_id, first_trip, subject, prior_origin, origin, day, first_start,
         first_start + timedelta(minutes=20), later_id, later_trip, subject, destination,
         later_destination, day + timedelta(days=1), later_start, later_start + timedelta(minutes=20)))
    monkeypatch.setattr(runtime, "raw_request", lambda _path, ids: {"evidence": [{"id": item} for item in ids]})
    ordering_fields = ("trip_id", "subject_ref", "origin", "destination", "departure_start", "departure_end")
    before, after = [dict(zip(ordering_fields, row)) for row in database.execute("""SELECT o.trip_id,o.subject_ref,o.origin,o.destination,
        o.departure_start,o.departure_end FROM observations o WHERE o.trip_id IN (%s,%s) ORDER BY o.departure_start""",
        (first_trip, later_trip)).fetchall()]
    from safarhub_catalog.catalog import ordering
    assert ordering(database, before, after) == "INDETERMINATE"
    assert ordering(database, before, after,
                    route_policy_override=((origin, destination), (60, 60, 0))) == "FEASIBLE"
    assert database.execute("SELECT count(*) FROM observations WHERE expires_at>now() AND "
                            "(origin=%s OR destination=%s OR origin=%s OR destination=%s)",
                            (origin, origin, destination, destination)).fetchone()[0] == 2
    complete = admin_api._route_impact(database, origin, destination, proposed_bounds=(60, 60, 0))
    monkeypatch.setattr(admin_api, "ROUTE_IMPACT_SCAN_LIMIT", 1)
    bounded = admin_api._route_impact(database, origin, destination, proposed_bounds=(60, 60, 0))

    assert complete["reposition_impact"] == 1
    assert complete["complete"] is True
    assert bounded["complete"] is False


def test_route_preview_noop_with_nonzero_buffer_shared_by_travel_and_reposition(database, monkeypatch):
    from datetime import date, timedelta

    suffix = uuid4().hex[:8]
    prior_origin, origin, destination, later_destination = [
        add_place(database, f"Shared cache {suffix} {i}") for i in range(4)]
    database.execute("INSERT INTO route_policies VALUES "
                     "(%s,%s,30,30,30,1),(%s,%s,1,1,0,1)",
                     (origin, destination, prior_origin, origin))
    subject = uuid4()
    database.execute("INSERT INTO subjects(subject_ref,state) VALUES (%s,'VERIFIED')", (subject,))
    day = date.today() + timedelta(days=1)
    base = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
    trips = [UUID(int=(1 << 120) + index) for index in (1, 2, 3)]
    observations = [
        (uuid4(), trips[0], origin, destination, base.replace(hour=7, minute=50),
         base.replace(hour=8)),
        (uuid4(), trips[1], prior_origin, origin, base.replace(hour=9, minute=30),
         base.replace(hour=9, minute=30)),
        (uuid4(), trips[2], destination, later_destination, base.replace(hour=10, minute=1),
         base.replace(hour=10, minute=1)),
    ]
    with database.cursor() as cursor:
        cursor.executemany("""INSERT INTO observations
            (evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,confidence,service_day,
             departure_start,departure_end,seats,authored_at,expires_at)
            VALUES (%s,0,%s,%s,%s,%s,'EXACT','HIGH',%s,%s,%s,2,now(),now()+interval '2 days')""",
            [(evidence, trip, subject, first, last, day, start, end)
             for evidence, trip, first, last, start, end in observations])
    active_ids = {str(row[0]) for row in observations}
    monkeypatch.setattr(runtime, "raw_request", lambda _path, ids: {"evidence": [
        {"id": item} for item in ids if item in active_ids
    ]})

    result = admin_api._route_impact(database, origin, destination, proposed_bounds=(30, 30, 30))

    assert result["direct_impact"] == result["reposition_impact"] == 0
    assert result["complete"] is True


def test_route_preview_avoids_unbounded_trip_count_scan(database, monkeypatch):
    suffix = uuid4().hex[:8]
    origin, destination = f"Preview Bound A {suffix}", f"Preview Bound B {suffix}"
    add_place(database, origin)
    add_place(database, destination)
    first, last = admin_api.resolve_place(database, origin), admin_api.resolve_place(database, destination)
    claims = {"environment": "test", "principal": "route-admin", "grants": [{
        "role": "ROUTE_EDITOR", "environment": "test", "scope_type": "route",
        "scope_id": f"{first}:{last}",
    }]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(admin_api, "_active_route_trips", lambda *_: (_ for _ in ()).throw(
        AssertionError("preview must use its bounded population")))
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": []})

    result = admin_api.dispatch(database, "/admin/routes", {
        "action": "preview", "origin": origin, "destination": destination,
        "minimum_minutes": "30", "maximum_minutes": "90", "buffer_minutes": "10",
    }, "verified-by-test")

    assert result["affected_active_trips"] == 0
    assert result["complete"] is True


def test_replay_idempotency_status_survives_completion_and_is_source_scoped(database, monkeypatch):
    source, evidence_id, event_id = uuid4(), uuid4(), uuid4()
    event = {"event_id": str(event_id), "event_type": "raw.message_persisted.v1", "schema_version": 1,
             "occurred_at": datetime.now(UTC).isoformat(), "producer": "ta-raw-ingest", "environment": "test",
             "aggregate": {"type": "MessageVersion", "id": str(evidence_id), "version": 1},
             "correlation_id": str(uuid4()), "causation_id": None, "source_authorization_revision": 1,
             "payload": {"raw_version_id": str(evidence_id), "authorization_revision": 1, "content_hash": "a" * 64}}
    database.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                     "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
    database.commit()
    claims = {"environment": "test", "principal": "ops-user", "grants": [
        {"role": "OPS", "environment": "test", "scope_type": "service", "scope_id": "catalog"},
        {"role": "OPS", "environment": "test", "scope_type": "source", "scope_id": str(source)},
    ]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": [{"id": str(evidence_id),
                                                                            "source_id": str(source)}]})
    payload = {"action": "replay", "event_id": str(event_id), "reason": "retry selected event",
               "idempotency_key": "same-key"}
    first = admin_api.dispatch(database, "/admin/operations", payload, "verified-by-test")
    alias_payload = {**payload, "idempotency_key": "same-key-alias"}
    alias = admin_api.dispatch(database, "/admin/operations", alias_payload, "verified-by-test")
    assert alias["job_id"] == first["job_id"] and alias["status"] == "PENDING"
    database.execute("UPDATE replay_jobs SET status='SUCCEEDED',finished_at=now() WHERE job_id=%s",
                     (first["job_id"],))
    repeated = admin_api.dispatch(database, "/admin/operations", payload, "verified-by-test")
    assert repeated["job_id"] == first["job_id"] and repeated["status"] == "SUCCEEDED"
    assert repeated["status_url"].endswith(first["job_id"])
    alias_repeated = admin_api.dispatch(database, "/admin/operations", alias_payload, "verified-by-test")
    assert alias_repeated["job_id"] == first["job_id"] and alias_repeated["status"] == "SUCCEEDED"
    with pytest.raises(ServiceError) as conflict:
        admin_api.dispatch(database, "/admin/operations", {**payload, "reason": "different reason"},
                           "verified-by-test")
    assert conflict.value.code == "conflict"
    status = admin_api.dispatch(database, "/admin/operations",
                                {"action": "replay-status", "job_id": first["job_id"]},
                                "verified-by-test")
    assert status["status"] == "SUCCEEDED" and status["error_code"] is None
    database.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))


def test_parse_history_links_only_to_scoped_committed_offer_and_review(database, monkeypatch):
    evidence_id, source, subject, event_id = uuid4(), uuid4(), uuid4(), uuid4()
    origin, destination = add_place(database, "Parse origin"), add_place(database, "Parse destination")
    database.execute("INSERT INTO review_cases(evidence_id,offer_index,reason,source_id,subject_ref) "
                     "VALUES (%s,0,'UNRESOLVED_OFFER',%s,%s)", (evidence_id, source, subject))
    database.execute("INSERT INTO observations(evidence_id,offer_index,trip_id,subject_ref,origin,destination,time_kind,"
                     "confidence,service_day,authored_at,expires_at) VALUES (%s,0,%s,%s,%s,%s,'DATE','HIGH',"
                     "current_date,now(),now()+interval '1 day')",
                     (evidence_id, uuid4(), subject, origin, destination))
    database.execute("INSERT INTO parse_attempts(attempt_id,event_id,evidence_id,method,parser_revision,result,"
                     "audit_correlation) VALUES (%s,%s,%s,'RULES','rules-1','SUCCEEDED',%s)",
                     (uuid4(), event_id, evidence_id, uuid4()))
    claims = {"environment": "test", "principal": "ops-reviewer", "grants": [
        {"role": "OPS", "environment": "test", "scope_type": "service", "scope_id": "catalog"},
        {"role": "OPS", "environment": "test", "scope_type": "source", "scope_id": str(source)},
        {"role": "REVIEWER", "environment": "test", "scope_type": "source", "scope_id": str(source)},
    ]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": [{"id": str(evidence_id),
                                                                            "source_id": str(source)}]})
    parsing = admin_api.dispatch(database, "/admin/parsing", {}, "verified-by-test")["attempts"][0]
    assert parsing["case_url"] == f"/reviews?case_ref={evidence_id}&offer_index=0"
    assert parsing["catalog_url"] == f"/catalog?evidence_id={evidence_id}"
    committed = admin_api.dispatch(database, "/admin/catalog",
                                   {"action": "evidence", "evidence_id": str(evidence_id)},
                                   "verified-by-test")["trips"]
    assert len(committed) == 1 and committed[0]["offer_index"] == 0
    json.dumps(committed)
    assert committed[0]["evidence_id"] == str(evidence_id)
    assert committed[0]["date"] == datetime.now(UTC).date().isoformat()


def test_parallel_replay_enqueues_with_same_key_claim_one_audited_job(database, monkeypatch):
    source, evidence_id, event_id = uuid4(), uuid4(), uuid4()
    event = {"event_id": str(event_id), "event_type": "raw.message_persisted.v1", "schema_version": 1,
             "occurred_at": datetime.now(UTC).isoformat(), "producer": "ta-raw-ingest", "environment": "test",
             "aggregate": {"type": "MessageVersion", "id": str(evidence_id), "version": 1},
             "correlation_id": str(uuid4()), "causation_id": None, "source_authorization_revision": 1,
             "payload": {"raw_version_id": str(evidence_id), "authorization_revision": 1, "content_hash": "b" * 64}}
    database.execute("INSERT INTO dead_letter_events(event_id,consumer,envelope,failure_reason,delivery_attempt) "
                     "VALUES (%s,'ta-catalog',%s,'HANDLER_FAILED',5)", (event_id, Jsonb(event)))
    database.commit()
    actor = f"parallel-ops-{event_id}"
    idempotency_key = f"parallel-same-key-{event_id}"
    claims = {"environment": "test", "principal": actor, "grants": [
        {"role": "OPS", "environment": "test", "scope_type": "global", "scope_id": "*"},
    ]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    monkeypatch.setattr(runtime, "raw_request", lambda *_: {"evidence": [{"id": str(evidence_id),
                                                                            "source_id": str(source)}]})
    payload = {"action": "replay", "event_id": str(event_id), "reason": "parallel retry",
               "idempotency_key": idempotency_key}
    alias_payload = {**payload, "idempotency_key": f"parallel-alias-{event_id}"}
    def enqueue(request_payload):
        with psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                             password=Path("/run/secrets/catalog_app").read_text()) as conn:
            return admin_api.dispatch(conn, "/admin/operations", request_payload, "verified-by-test")
    with ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(enqueue, (payload, payload, alias_payload)))
    assert results[0]["job_id"] == results[1]["job_id"]
    assert results[0]["status_url"] == results[1]["status_url"]
    assert database.execute("SELECT count(*) FROM replay_job_idempotency WHERE actor=%s "
                            "AND environment='test' AND job_id=%s",
                            (actor, results[0]["job_id"])).fetchone()[0] == 2


def test_replay_audit_uses_current_source_scope_masks_actor_and_retains_only_terminal_rows(database, monkeypatch):
    source, other_source = str(uuid4()), str(uuid4())
    first_job, second_job, pending_job = uuid4(), uuid4(), uuid4()
    event_ids = (uuid4(), uuid4(), uuid4())
    actor = "+998901234567@example.com"
    for job_id, event_id, job_source, status, revision, age in (
        (first_job, event_ids[0], source, "SUCCEEDED", 4, "60 days"),
        (second_job, event_ids[1], other_source, "FAILED", None, "60 days"),
        (pending_job, event_ids[2], source, "PENDING", None, "60 days"),
    ):
        database.execute("""INSERT INTO replay_jobs
            (job_id,event_id,consumer,actor,environment,reason,status,source_id,source_authorization_revision,created_at)
            VALUES (%s,%s,'ta-catalog',%s,'test','private contact reason',%s,%s,%s,now()-(%s)::interval)""",
            (job_id, event_id, actor, status, job_source, revision, age))
    assert not database.execute("SELECT has_column_privilege(current_user,'catalog.replay_jobs','actor','UPDATE')").fetchone()[0]
    assert database.execute("SELECT has_column_privilege(current_user,'catalog.replay_jobs','status','UPDATE')").fetchone()[0]
    assert not database.execute("SELECT has_table_privilege(current_user,'catalog.replay_jobs','DELETE')").fetchone()[0]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with database.transaction():
            database.execute("UPDATE replay_jobs SET actor='forged' WHERE job_id=%s", (first_job,))
    claims = {"environment": "test", "principal": "auditor", "grants": [
        {"role": "OPS", "environment": "test", "scope_type": "source", "scope_id": source},
        {"role": "AUDITOR", "environment": "test", "scope_type": "service", "scope_id": "catalog"},
        {"role": "AUDITOR", "environment": "test", "scope_type": "source", "scope_id": source},
    ]}
    monkeypatch.setattr(admin_api, "_context", lambda *_: claims)
    result = admin_api.dispatch(database, "/admin/operations", {"action": "audit", "limit": 200}, "signed")
    assert len(result["actions"]) == 2
    assert {row["target_ref"] for row in result["actions"]} == {str(event_ids[0]), str(event_ids[2])}
    assert result["actions"][0]["actor_ref"].startswith("catalog:actor:v1:")
    assert any(row["source_authorization_revision"] == 4 for row in result["actions"])
    assert actor not in repr(result) and "private contact reason" not in repr(result)
    assert all(row["reason_code"] == "OPERATOR_REQUEST" and "source_id" in row for row in result["actions"])

    monkeypatch.setenv("CATALOG_REPLAY_AUDIT_RETENTION_DAYS", "30")
    monkeypatch.setenv("CATALOG_REPLAY_AUDIT_RETENTION_BATCH", "1")
    with pytest.raises(ServiceError) as denied:
        admin_api.dispatch(database, "/admin/operations", {"action": "audit-retention"}, "signed")
    assert denied.value.status == 403
    assert database.execute("SELECT count(*) FROM replay_jobs WHERE job_id=ANY(%s)",
                            ([first_job, second_job],)).fetchone()[0] == 2

    import sys
    class ExistingConnection:
        def __enter__(self):
            return database

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(runtime, "connect", lambda: ExistingConnection())
    monkeypatch.setattr(sys, "argv", ["catalog-admin", "prune-replay-audit"])
    admin.main()
    assert database.execute("SELECT count(*) FROM replay_jobs WHERE job_id=ANY(%s)",
                             ([first_job, second_job],)).fetchone()[0] == 1
    assert database.execute("SELECT count(*) FROM replay_jobs WHERE job_id=%s", (pending_job,)).fetchone()[0] == 1
    database.execute("DELETE FROM dead_letter_events WHERE event_id=%s", (event_id,))


def test_catalog_retention_function_rejects_null_batch_size(database):
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        with database.transaction():
            database.execute("SELECT catalog.prune_replay_jobs(30,NULL)")


def test_test_runtime_can_disable_background_replay_consumer(monkeypatch):
    started = []

    class FakeThread:
        def __init__(self, *, target, daemon):
            started.append((target, daemon))

        def start(self):
            pass

    monkeypatch.setattr(runtime, "Thread", FakeThread)
    monkeypatch.setenv("SAFARHUB_REPLAY_WORKER_ENABLED", "0")
    runtime.start_background_workers()
    assert [target for target, _daemon in started] == [runtime.worker, runtime.policy_worker]
    assert all(daemon for _target, daemon in started)
