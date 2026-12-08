from collections import OrderedDict
from datetime import date, datetime, timezone
from hashlib import sha256
from os import environ
from threading import Thread
from time import sleep

import psycopg

from safarhub_contracts.broker import connect_broker
from safarhub_contracts.delivery import RabbitConsumer
from safarhub_contracts.internal_http import post, secret, serve, verify_token
from safarhub_contracts.admin_fence import lock_message, lock_subject

from .catalog import process_evidence, recheck_policy_outbox, search, withdraw
from .dedup import fingerprint
from .extract import extract, looks_like_ride
from .openrouter import OpenRouter, supplement, transport
from .parse_attempts import begin as begin_attempt, finish as finish_attempt
from .replay import ReplayInactiveEvidence, execute_one as execute_replay
from .runtime_state import BROKER_READY


RAW_API = "http://raw-api:8080"
ADMIN_API = "http://admin-api:8088"
RULE_CACHE = OrderedDict()


def connect():
    return psycopg.connect(host="postgres", dbname="safarhub", user="catalog_app",
                           password=secret("catalog_app"), connect_timeout=5)


def raw_request(path, ids):
    return post(RAW_API, path, {"ids": sorted(ids)}, secret("catalog_token"))


def authorize_replay_actor(actor, environment, source_id):
    result = post(ADMIN_API, "/internal/catalog/replay-authorize",
                  {"actor": actor, "environment": environment, "source_id": source_id},
                  secret("admin_internal_token"))
    return result.get("allowed") is True


def allowed(ids):
    return set(raw_request("/allowed", ids)["ids"]) if ids else set()


def handle(db, event, *, strict_replay=False):
    evidence_id = event["payload"]["raw_version_id"]
    if event["event_type"] == "raw.message_revoked.v1":
        RULE_CACHE.clear()
        withdraw(db, evidence_id)
        return
    evidence = raw_request("/evidence", [evidence_id])["evidence"]
    if evidence is None:
        if strict_replay:
            raise ReplayInactiveEvidence("current evidence gate is closed")
        return
    text = evidence["text"]
    event_id = event.get("event_id") or event.get("id")
    if not event_id:
        # Rabbit delivery identity is stable even for older event envelopes.
        event_id = event.get("payload", {}).get("event_id")
    event_id = event_id or evidence_id
    if not looks_like_ride(text):
        attempt, _correlation, started = begin_attempt(
            connect, event_id=event_id, evidence_id=evidence_id, method="SKIPPED")
        finish_attempt(connect, attempt, started, result="SKIPPED", error_code="NOT_RIDE")
        current_gate = (lambda: str(evidence_id) in allowed({str(evidence_id)})) if strict_replay else None
        projected = process_evidence(
            db, evidence_id, evidence, offers=[], environment=environ["SAFARHUB_ENV"],
            current_gate=current_gate,
        )
        if projected is None and strict_replay:
            raise ReplayInactiveEvidence("current evidence gate is closed")
        return
    attempt, _correlation, started = begin_attempt(
        connect, event_id=event_id, evidence_id=evidence_id, method="RULES")
    context = fingerprint(text, evidence["scope"], "uz", "rules-1")
    cache_key = context, sha256(text.encode()).digest()
    offers = RULE_CACHE.get(cache_key)
    if offers is None:
        offers = extract(text)
        if offers and not any(offer.needs_review for offer in offers):
            RULE_CACHE[cache_key] = offers
            if len(RULE_CACHE) > 128:
                RULE_CACHE.popitem(last=False)
    finish_attempt(connect, attempt, started, result="SUCCEEDED" if offers else "SKIPPED",
                   error_code=None if offers else "RULES_NO_MATCH")
    rules_offers = list(offers)
    ai_enabled = environ.get("SAFARHUB_AI_ENABLED") == "1"
    needs_ai = not offers or any(offer.needs_review for offer in offers)
    if needs_ai and not evidence.get("ai_allowed"):
        attempt, _correlation, started = begin_attempt(
            connect, event_id=event_id, evidence_id=evidence_id, method="SKIPPED")
        finish_attempt(connect, attempt, started, result="SKIPPED", error_code="AI_PERMISSION_MISSING")
        offers = rules_offers
        _record_fallback(connect, event_id, evidence_id, rules_offers)
    elif needs_ai and ai_enabled:
        attempt, _correlation, started = begin_attempt(
            connect, event_id=event_id, evidence_id=evidence_id, method="AI",
            provider="openrouter", model="openai/gpt-6-luna")
        try:
            model = OpenRouter(transport(secret("openrouter_api_key")))
            def extract_missing(line):
                if not looks_like_ride(line):
                    return None
                return _dispatch_ai(model, line, evidence, evidence_id)

            offers, ai_result, ai_error = _complete_offers(
                model, text, evidence, evidence_id, rules_offers, extract_missing)
            finish_attempt(connect, attempt, started, result=ai_result,
                           error_code=ai_error, telemetry=model.last_telemetry)
            if ai_result != "SUCCEEDED":
                _record_fallback(connect, event_id, evidence_id, rules_offers)
        except Exception as error:
            offers = rules_offers
            finish_attempt(connect, attempt, started, result="FAILED",
                           error_code="PROVIDER_TIMEOUT" if "timeout" in type(error).__name__.lower()
                           else "PROVIDER_ERROR")
            _record_fallback(connect, event_id, evidence_id, rules_offers)
    elif needs_ai and not ai_enabled:
        attempt, _correlation, started = begin_attempt(
            connect, event_id=event_id, evidence_id=evidence_id, method="SKIPPED")
        finish_attempt(connect, attempt, started, result="SKIPPED", error_code="AI_DISABLED")
        offers = rules_offers
        _record_fallback(connect, event_id, evidence_id, rules_offers)
    current_gate = (lambda: str(evidence_id) in allowed({str(evidence_id)})) if strict_replay else None
    projected = process_evidence(
        db, evidence_id, evidence, offers=offers, environment=environ["SAFARHUB_ENV"],
        current_gate=current_gate,
    )
    if projected is None and strict_replay:
        raise ReplayInactiveEvidence("current evidence gate is closed")


def _complete_offers(model, text, evidence, evidence_id, rules_offers, extract_missing):
    """Return offers and the outcome of actual provider dispatches, not merge contents."""
    dispatch_before = model.dispatch_count
    success_before = model.success_count
    outcomes = []

    def observed_extract(line):
        before_dispatch = model.dispatch_count
        before_success = model.success_count
        if hasattr(model, "last_error"):
            model.last_error = None
        result = extract_missing(line)
        dispatched = model.dispatch_count - before_dispatch
        succeeded = model.success_count - before_success
        error = getattr(model, "last_error", None)
        if succeeded:
            outcomes.append("SUCCEEDED")
        elif error == "AI_PERMISSION_MISSING":
            outcomes.append("SCOPE_DENIED")
        elif dispatched:
            outcomes.append(error if error in {"PROVIDER_TIMEOUT", "INVALID_MODEL_RESPONSE"}
                            else "PROVIDER_ERROR")
        else:
            outcomes.append("NO_SUPPORTED_SUPPLEMENT")
        return result

    if rules_offers:
        merged = supplement(text, rules_offers, observed_extract)
    else:
        merged = _dispatch_ai(model, text, evidence, evidence_id) or []
    dispatches = model.dispatch_count - dispatch_before
    successes = model.success_count - success_before
    if successes and all(outcome == "SUCCEEDED" for outcome in outcomes):
        return merged, "SUCCEEDED", None
    if successes:
        counts = {
            reason: outcomes.count(reason)
            for reason in ("SCOPE_DENIED", "PROVIDER_TIMEOUT", "INVALID_MODEL_RESPONSE",
                           "PROVIDER_ERROR", "NO_SUPPORTED_SUPPLEMENT")
        }
        reason = "_".join(f"{name}_{count}" for name, count in counts.items() if count)
        return list(merged), "PARTIAL", f"PARTIAL_{reason}"
    if model.last_error == "AI_PERMISSION_MISSING":
        return list(rules_offers), "SKIPPED", "AI_PERMISSION_MISSING"
    if dispatches == 0:
        return list(rules_offers), "SKIPPED", "NO_SUPPORTED_SUPPLEMENT"
    return list(rules_offers), "FAILED", model.last_error or "INVALID_MODEL_RESPONSE"


def _record_fallback(db_factory, event_id, evidence_id, rules_offers):
    attempt, _correlation, started = begin_attempt(
        db_factory, event_id=event_id, evidence_id=evidence_id, method="FALLBACK")
    retained = bool(rules_offers)
    finish_attempt(db_factory, attempt, started, result="SUCCEEDED" if retained else "FAILED",
                   error_code="RULES_CANDIDATES_RETAINED" if retained else "NO_RULES_CANDIDATES")


def _dispatch_ai(model, text, evidence, evidence_id):
    """Serialize each provider dispatch with current consent and revocation fences."""
    source_id = evidence.get("scope")
    subject_ref = evidence.get("subject_ref")
    message_id = evidence.get("message_id")
    if not source_id or not subject_ref or not message_id:
        return None
    environment = environ["SAFARHUB_ENV"]
    with connect() as guard:
        with guard.transaction():
            lock_subject(guard, environment, source_id, subject_ref)
            lock_message(guard, environment, source_id, message_id)
            latest = raw_request("/evidence", [evidence_id])["evidence"]
            if latest is None or not latest.get("ai_allowed"):
                model.last_error = "AI_PERMISSION_MISSING"
                return None
            return model.extract(text, allowed=True)


def worker():
    while True:
        try:
            environment = environ["SAFARHUB_ENV"]
            with connect_broker("catalog", environment) as broker, connect() as db:
                channel = broker.channel()
                consumer = RabbitConsumer(channel, "ta-catalog", environment=environment)
                BROKER_READY.set()
                for method, properties, body in channel.consume(consumer.queue):
                    consumer.handle(db, method.delivery_tag, properties, body, handle)
        except Exception:
            BROKER_READY.clear()
            sleep(2)


def policy_worker():
    while True:
        try:
            with connect() as db:
                recheck_policy_outbox(db, allowed, limit=10)
        except Exception:
            pass
        sleep(2)


def replay_worker():
    environment = environ.get("SAFARHUB_ENV", "dev")
    while True:
        try:
            if not execute_replay(connect, raw_request,
                                  lambda db, event: handle(db, event, strict_replay=True), environment=environment,
                                  actor_authorize=authorize_replay_actor):
                sleep(1)
        except Exception:
            sleep(2)


def dispatch(path, payload, header):
    if path.startswith("/admin/"):
        from .admin_api import dispatch as admin_dispatch
        with connect() as db:
            return admin_dispatch(db, path, payload, header)
    verify_token(header, "catalog_search_token")
    if path != "/search":
        raise ValueError("Unknown path")
    origin, destination = (payload[field] for field in ("origin", "destination"))
    if not isinstance(origin, str) or not isinstance(destination, str) or max(len(origin), len(destination)) > 80:
        raise ValueError("Invalid places")
    day = date.fromisoformat(payload["date"]) if payload.get("date") else None
    period = payload.get("period")
    if period is not None and period not in {"MORNING", "AFTERNOON", "EVENING"}:
        raise ValueError("Invalid period")
    window = None
    if payload.get("from") or payload.get("to"):
        window = tuple(datetime.fromisoformat(payload[field]) for field in ("from", "to"))
        if period or any(value.tzinfo is None for value in window) or window[0] > window[1]:
            raise ValueError("Invalid window")
    with connect() as db:
        rows = search(db, origin, destination, now=datetime.now(timezone.utc), allowed=allowed,
                      service_day=day, period=period, window=window, after=payload.get("after"),
                      strict=environ.get("SAFARHUB_STRICT_POLICY") == "1")
    return {"trips": rows}


def ready():
    if not BROKER_READY.is_set():
        return False
    with connect() as db:
        return db.execute("SELECT to_regclass('catalog.observations')").fetchone()[0] is not None


def start_background_workers():
    targets = [worker, policy_worker]
    if environ.get("SAFARHUB_REPLAY_WORKER_ENABLED", "1").strip() == "1":
        targets.append(replay_worker)
    for target in targets:
        Thread(target=target, daemon=True).start()


if __name__ == "__main__":
    start_background_workers()
    serve(dispatch, port=8080, ready=ready)
