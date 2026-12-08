from __future__ import annotations

from time import monotonic
from uuid import uuid4


def begin(db_factory, *, event_id, evidence_id, method, provider=None, model=None):
    """Commit a safe parser start outside the consumer's business transaction."""
    attempt_id, correlation = uuid4(), uuid4()
    with db_factory() as db:
        db.execute(
            """INSERT INTO parse_attempts(attempt_id,event_id,evidence_id,method,parser_revision,
                       provider,model,result,audit_correlation)
                 VALUES (%s,%s,%s,%s,'rules-1',%s,%s,'STARTED',%s)""",
            (attempt_id, event_id, evidence_id, method, provider, model, correlation),
        )
    return attempt_id, correlation, monotonic()


def finish(db_factory, attempt_id, started, *, result, error_code=None, telemetry=None):
    telemetry = telemetry or {}
    safe = {}
    for source, target, maximum in (
        ("prompt_tokens", "input_tokens", 10_000_000),
        ("completion_tokens", "output_tokens", 10_000_000),
        ("cost", "cost_micros", 10**15),
    ):
        value = telemetry.get(source)
        try:
            if source == "cost":
                value = round(float(value) * 1_000_000)
            if type(value) is int and 0 <= value <= maximum:
                safe[target] = value
        except (TypeError, ValueError, OverflowError):
            pass
    with db_factory() as db:
        db.execute(
            """UPDATE parse_attempts SET result=%s,error_code=%s,latency_ms=%s,
                       input_tokens=%s,output_tokens=%s,cost_micros=%s,finished_at=now()
                 WHERE attempt_id=%s AND result='STARTED'""",
            (result, error_code, max(0, min(2_147_483_647, round((monotonic()-started)*1000))),
             safe.get("input_tokens"), safe.get("output_tokens"), safe.get("cost_micros"), attempt_id),
        )
