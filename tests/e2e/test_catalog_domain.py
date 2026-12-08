from datetime import datetime, timezone

import pytest

from safarhub_catalog.dedup import fingerprint
from safarhub_catalog.extract import extract, looks_like_ride
from safarhub_catalog.openrouter import MODEL, OpenRouter, supplement
from safarhub_catalog.scheduling import evaluate_pair
from safarhub_catalog.time import resolve_time


def test_extracts_multiple_source_spans_and_unknown_seats():
    text = "Toshkent → Samarqand, ertaga ertalab, 2 ta joy\nSamarqand → Buxoro, 18:30"
    first, second = extract(text)
    assert (first.origin, first.destination, first.when, first.seats) == (
        "Toshkent", "Samarqand", "ertaga ertalab", 2,
    )
    assert text[first.start:first.end].endswith("2 ta joy")
    assert second.seats is None
    assert extract("Toshkent → Samarqand, 100 ta joy")[0].needs_review
    assert extract("Men 6 da boraman")[0].needs_review
    variant = extract("Toshkent → Samarqand | 2026-11-22 07:00 | 2 o‘rin")[0]
    assert (variant.destination, variant.when, variant.seats) == ("Samarqand", "2026-11-22 07:00", 2)


def test_cache_key_binds_parser_context():
    base = fingerprint(" A → B ", "scope-a", "uz", "rules-1")
    assert base == fingerprint("a → b", "scope-a", "uz", "rules-1")
    assert base != fingerprint("a → b", "scope-b", "uz", "rules-1")
    assert base != fingerprint("a → b", "scope-a", "uz", "rules-2")


def test_chatter_does_not_trigger_trip_extraction():
    assert not looks_like_ride("Assalomu alaykum, guruhda yangilik bormi?")
    assert looks_like_ride("Toshkentdan Samarqandga ertaga")
    assert looks_like_ride("Samarqand → Buxoro")


@pytest.mark.parametrize(("posted_hour", "expected"), [(4, 6), (14, 18), (19, None)])
def test_author_local_time_disambiguates_short_hour(posted_hour, expected):
    authored = datetime.fromisoformat(f"2026-11-19T{posted_hour:02d}:00:00+05:00")
    resolution = resolve_time("6 da", authored, "Asia/Tashkent")
    assert (resolution.start.hour if resolution.start else None) == expected


def test_period_only_does_not_invent_departure():
    authored = datetime(2026, 11, 18, 20, tzinfo=timezone.utc)
    resolution = resolve_time("ertaga ertalab", authored, "Asia/Tashkent")
    assert resolution.kind == "PERIOD"
    assert resolution.service_date.isoformat() == "2026-11-20"
    assert resolution.start is None
    assert resolution.expires_at.hour == 12


def test_explicit_date_is_kept_and_unavailable_route_stays_indeterminate():
    authored = datetime.fromisoformat("2026-11-19T04:00:00+05:00")
    offer = extract("Toshkent → Samarqand, 2026-11-22 07:00, 2 ta joy")[0]
    first = resolve_time(offer.when, authored, "Asia/Tashkent")
    second = resolve_time("2026-11-22 08:30", authored, "Asia/Tashkent")
    assert first.service_date.isoformat() == "2026-11-22"
    assert evaluate_pair(first, second, None) == "INDETERMINATE"
    assert evaluate_pair(first, second, (60, 120)) == "INDETERMINATE"
    assert evaluate_pair(first, second, (120, 150)) == "INFEASIBLE"
    assert evaluate_pair(first, second, (50, 60)) == "FEASIBLE"


def test_openrouter_requires_authorization_and_removes_contact_before_request():
    sent = []

    def send(payload):
        sent.append(payload)
        return {"choices": [{"message": {"content": (
            '{"offers":[{"origin":"Toshkent","destination":"Olot","when":"ertaga","seats":null}]}'
        )}}]}

    provider = OpenRouter(send)
    text = "Toshkentdan Olotga ertaga +998 90 123 45 67"
    assert provider.extract(text, allowed=False) is None
    assert not sent
    assert provider.extract(text, allowed=True)[0].destination == "Olot"
    request = sent[0]
    assert request["model"] == MODEL == "openai/gpt-6-luna"
    assert request["provider"]["data_collection"] == "deny"
    assert request["provider"]["zdr"]
    assert "998" not in request["messages"][-1]["content"]


def test_llm_only_receives_unresolved_line_and_keeps_rule_offer():
    original = "Toshkent → Buxoro, ertalab\nSamarqanddan Olotga ertaga"
    calls = []

    def model(line):
        calls.append(line)
        return extract("Samarqand → Olot, ertaga")

    first, second = supplement(original, extract(original), model)
    assert calls == ["Samarqanddan Olotga ertaga"]
    assert first.destination == "Buxoro"
    assert second.destination == "Olot"
    assert original[second.start:second.end] == calls[0]
