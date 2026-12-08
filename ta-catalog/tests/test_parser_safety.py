import json

from safarhub_catalog.openrouter import MODEL, OpenRouter
from safarhub_catalog.runtime import _complete_offers, _dispatch_ai, _record_fallback
from safarhub_catalog.extract import Offer


def test_openrouter_uses_pinned_model_and_only_keeps_validated_usage():
    seen = {}
    def send(payload):
        seen.update(payload)
        return {"choices": [{"message": {"content": json.dumps({"offers": [{
            "origin": "Toshkent", "destination": "Samarqand", "when": "ertaga", "seats": 2,
        }]})}}], "usage": {"prompt_tokens": 12, "completion_tokens": 20, "cost": 0.001}}
    model = OpenRouter(send)
    offers = model.extract("Toshkentdan Samarqandga ertaga 2 ta joy", allowed=True)
    assert offers and seen["model"] == "openai/gpt-6-luna" == MODEL
    assert model.last_telemetry == {"prompt_tokens": 12, "completion_tokens": 20, "cost": 0.001}


def test_openrouter_classifies_timeout_and_invalid_response_without_provider_text():
    timed_out = OpenRouter(lambda _payload: (_ for _ in ()).throw(TimeoutError("contains private detail")))
    assert timed_out.extract("Toshkentdan Samarqandga", allowed=True) is None
    assert timed_out.last_error == "PROVIDER_TIMEOUT"
    malformed = OpenRouter(lambda _payload: {"choices": [{"message": {"content": "not json"}}]})
    assert malformed.extract("Toshkentdan Samarqandga", allowed=True) is None
    assert malformed.last_error == "INVALID_MODEL_RESPONSE"
    denied = OpenRouter(lambda _payload: (_ for _ in ()).throw(AssertionError("must not dispatch")))
    assert denied.extract("Toshkentdan Samarqandga", allowed=False) is None
    assert denied.last_error == "AI_PERMISSION_MISSING"


def test_ai_dispatch_rechecks_current_permission_under_shared_subject_and_message_fences(monkeypatch):
    calls = []
    class Transaction:
        def __enter__(self): return self
        def __exit__(self, *_): return False
    class Guard:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def transaction(self): return Transaction()
        def execute(self, query, params=()):
            calls.append((query, params))
    monkeypatch.setenv("SAFARHUB_ENV", "test")
    monkeypatch.setattr("safarhub_catalog.runtime.connect", lambda: Guard())
    monkeypatch.setattr("safarhub_catalog.runtime.raw_request", lambda _path, _ids: {
        "evidence": {"ai_allowed": True},
    })
    class Model:
        last_error = None
        def extract(self, text, *, allowed):
            assert allowed is True
            return [text]
    evidence = {"scope": "opaque-source", "subject_ref": "opaque-subject", "message_id": "opaque-message"}
    assert _dispatch_ai(Model(), "synthetic line", evidence, "synthetic-version") == ["synthetic line"]
    locks = [params[0] for query, params in calls if "pg_advisory_xact_lock" in query]
    assert locks == [
        "safarhub-admin-v1:subject:test:opaque-source:opaque-subject",
        "safarhub-admin-v1:message:test:opaque-source:opaque-message",
    ]


def test_ai_dispatch_skips_after_current_permission_is_withdrawn(monkeypatch):
    class Transaction:
        def __enter__(self): return self
        def __exit__(self, *_): return False
    class Guard:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def transaction(self): return Transaction()
        def execute(self, *_args): pass
    monkeypatch.setenv("SAFARHUB_ENV", "test")
    monkeypatch.setattr("safarhub_catalog.runtime.connect", lambda: Guard())
    monkeypatch.setattr("safarhub_catalog.runtime.raw_request", lambda *_: {"evidence": None})
    class Model:
        last_error = None
        def extract(self, *_args, **_kwargs): raise AssertionError("revoked evidence reached provider")
    result = _dispatch_ai(Model(), "synthetic line", {
        "scope": "opaque-source", "subject_ref": "opaque-subject", "message_id": "opaque-message",
    }, "synthetic-version")
    assert result is None


def test_regular_catalog_handler_keeps_missing_evidence_as_an_ackable_skip(monkeypatch):
    import safarhub_catalog.runtime as runtime

    monkeypatch.setattr(runtime, "raw_request", lambda *_args: {"evidence": None})
    event = {"event_type": "raw.message_persisted.v1", "payload": {"raw_version_id": "synthetic-version"}}

    assert runtime.handle(object(), event) is None


def test_ai_outcome_uses_real_dispatch_and_preserves_unresolved_rules_on_permission_denial(monkeypatch):
    rules = [Offer(None, None, None, 2, 0, 20, True)]
    model = OpenRouter(lambda _payload: (_ for _ in ()).throw(AssertionError("must not dispatch")))
    def denied(_line):
        model.last_error = "AI_PERMISSION_MISSING"
        return None
    offers, result, error = _complete_offers(model, "taksi 2 joy", {}, "v1", rules, denied)
    assert (offers, result, error) == (rules, "SKIPPED", "AI_PERMISSION_MISSING")
    assert model.dispatch_count == 0


def test_ai_timeout_and_invalid_response_are_failures_not_nonempty_rules_success(monkeypatch):
    rules = [Offer(None, None, None, 2, 0, 20, True)]
    for sender, expected in (
        (lambda _payload: (_ for _ in ()).throw(TimeoutError()), "PROVIDER_TIMEOUT"),
        (lambda _payload: {"choices": [{"message": {"content": "not json"}}]}, "INVALID_MODEL_RESPONSE"),
    ):
        model = OpenRouter(sender)
        offers, result, error = _complete_offers(model, "taksi 2 joy", {}, "v1", rules,
                                                  lambda line: model.extract(line, allowed=True))
        assert offers == rules and result == "FAILED" and error == expected
        assert model.dispatch_count == 1


def test_ai_does_not_claim_success_when_supplement_cannot_target_time_or_seats(monkeypatch):
    rules = [Offer("Toshkent", "Samarqand", None, None, 0, 20, True)]
    model = OpenRouter(lambda _payload: (_ for _ in ()).throw(AssertionError("no supported supplement")))
    offers, result, error = _complete_offers(model, "Toshkent Samarqand ertaga", {}, "v1", rules,
                                              lambda _line: None)
    assert offers == rules and result == "SKIPPED" and error == "NO_SUPPORTED_SUPPLEMENT"
    assert model.dispatch_count == 0


def test_partial_multi_offer_dispatch_records_later_failure_and_keeps_unresolved_rule():
    class Model:
        dispatch_count = 0
        success_count = 0
        last_error = None

    model = Model()
    rules = [Offer(None, None, None, None, 0, 5, True),
             Offer(None, None, None, None, 6, 11, True)]
    calls = 0

    def extract_missing(_line):
        nonlocal calls
        calls += 1
        model.dispatch_count += 1
        if calls == 1:
            model.success_count += 1
            model.last_error = None
            return [Offer("Toshkent", "Samarqand", "ertaga", None, 0, 5)]
        model.last_error = "PROVIDER_TIMEOUT"
        return None

    offers, result, error = _complete_offers(
        model, "route1\nroute2", {}, "v1", rules, extract_missing,
    )
    assert result == "PARTIAL" and error == "PARTIAL_PROVIDER_TIMEOUT_1"
    assert len(offers) == 2
    assert offers[0].origin == "Toshkent" and offers[0].destination == "Samarqand"
    assert offers[1] == rules[1] and offers[1].needs_review is True


def test_fallback_attempts_have_bounded_reason_and_truthful_result(monkeypatch):
    import safarhub_catalog.runtime as runtime
    records = []
    monkeypatch.setattr(runtime, "begin_attempt", lambda *_args, **kwargs: (kwargs["method"], "corr", 1))
    monkeypatch.setattr(runtime, "finish_attempt", lambda _connect, attempt, _started, **kwargs: records.append((attempt, kwargs)))
    runtime._record_fallback(None, "event", "evidence", [])
    runtime._record_fallback(None, "event", "evidence", [Offer("A", "B", None, 1, 0, 4)])
    assert records == [
        ("FALLBACK", {"result": "FAILED", "error_code": "NO_RULES_CANDIDATES"}),
        ("FALLBACK", {"result": "SUCCEEDED", "error_code": "RULES_CANDIDATES_RETAINED"}),
    ]
