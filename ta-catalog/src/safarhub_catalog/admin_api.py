from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from nacl.signing import VerifyKey
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from safarhub_contracts.internal_admin import verify_context
from safarhub_contracts.internal_http import ServiceError
from safarhub_contracts.audit_refs import opaque_actor_ref

from .catalog import add_place, decide_review, resolve_place, search, set_route_policy, validate_route_policy
from .dedup import normalized
from .extract import Offer
from .extract import redact_contacts


class AdminError(ServiceError):
    def __init__(self, code: str, details=None):
        super().__init__({"scope": 403, "invalid": 400, "stale": 412, "conflict": 409,
                          "not_found": 404}.get(code, 503), code, details)


def _context(route, payload, header):
    try:
        public_key = base64.b64decode(Path(os.environ.get(
            "SAFARHUB_SECRET_DIR", "/run/secrets")).joinpath("admin_public_key").read_text().strip(),
            validate=True)
        return verify_context(header, VerifyKey(public_key), environment=os.environ["SAFARHUB_ENV"],
                              audience="catalog", route=route, payload=payload)
    except Exception:
        raise AdminError("scope") from None


def _has_role(claims, role):
    return any(grant.get("role") == role and grant.get("environment") == claims["environment"]
               for grant in claims["grants"])


def _in_scope(claims, role, scope_type, scope_id):
    return _has_role(claims, role) and any(
        grant.get("role") == role and grant.get("environment") == claims["environment"]
        and (grant.get("scope_type") == "global"
             or (grant.get("scope_type") == scope_type and grant.get("scope_id") == scope_id))
        for grant in claims["grants"]
    )


def _evidence_metadata(ids):
    if not ids:
        return {}
    from .runtime import raw_request
    metadata = raw_request("/metadata", ids).get("evidence", [])
    return {item["id"]: item for item in metadata}


def _visible_evidence(claims, ids, role="REVIEWER"):
    metadata = _evidence_metadata(ids)
    return {item["id"]: item for item in metadata.values()
            if _in_scope(claims, role, "source", item["source_id"])}


def _safe_parsed_offer(db, candidate):
    """Project historical parser JSON through the same typed public shape as live offers."""
    if not isinstance(candidate, dict):
        return None
    origin = candidate.get("origin")
    destination = candidate.get("destination")
    origin_id = resolve_place(db, origin) if isinstance(origin, str) else None
    destination_id = resolve_place(db, destination) if isinstance(destination, str) else None
    origin_name = db.execute("SELECT name FROM places WHERE id=%s", (origin_id,)).fetchone() if origin_id else None
    destination_name = db.execute("SELECT name FROM places WHERE id=%s", (destination_id,)).fetchone() if destination_id else None
    day = candidate.get("service_day")
    try:
        day = date.fromisoformat(day).isoformat() if isinstance(day, str) else None
    except (TypeError, ValueError):
        day = None
    kind = candidate.get("time_kind")
    if not isinstance(kind, str) or kind not in {"EXACT", "RANGE", "PERIOD", "UNKNOWN"}:
        kind = "UNKNOWN"
    departure_start = candidate.get("departure_start")
    departure_end = candidate.get("departure_end")
    if kind in {"EXACT", "RANGE"}:
        try:
            departure_start = datetime.fromisoformat(departure_start)
            departure_end = datetime.fromisoformat(departure_end)
            if (departure_start.tzinfo is None or departure_end.tzinfo is None
                    or departure_start > departure_end):
                raise ValueError
            departure_start, departure_end = departure_start.isoformat(), departure_end.isoformat()
        except (TypeError, ValueError):
            kind, departure_start, departure_end = "UNKNOWN", None, None
    period = candidate.get("period")
    if not isinstance(period, str) or period not in {"MORNING", "AFTERNOON", "EVENING"}:
        period = None
    seats = candidate.get("seats")
    if not isinstance(seats, int) or isinstance(seats, bool) or not 0 <= seats <= 12:
        seats = None
    return {"origin": origin_name[0] if origin_name else None,
            "destination": destination_name[0] if destination_name else None,
            "service_day": day, "time_kind": kind,
            "departure_start": departure_start if kind in {"EXACT", "RANGE"} else None,
            "departure_end": departure_end if kind in {"EXACT", "RANGE"} else None,
            "period": period if kind == "PERIOD" else None, "seats": seats}


def _review_detail(db, claims, payload):
    try:
        evidence_id, offer_index = str(payload["case_ref"]), int(payload["offer_index"])
        from uuid import UUID
        evidence_id = str(UUID(evidence_id))
        if offer_index < 0:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise AdminError("invalid") from None
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""SELECT evidence_id,offer_index,reason,state,revision,source_id,subject_ref,
                    message_id,edit_revision,parsed_candidate FROM review_cases
                WHERE evidence_id=%s AND offer_index=%s""", (evidence_id, offer_index))
        case = cursor.fetchone()
    if not case:
        raise AdminError("not_found")
    raw_metadata = _evidence_metadata([evidence_id])
    raw_current = raw_metadata.get(evidence_id)
    current = (raw_current if raw_current and
               _in_scope(claims, "REVIEWER", "source", str(raw_current["source_id"])) else None)
    source_id = str(case["source_id"]) if case["source_id"] else None
    if raw_current is not None and current is None:
        raise AdminError("not_found")
    if current is None and (not source_id or not _in_scope(claims, "REVIEWER", "source", source_id)):
        raise AdminError("not_found")
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""SELECT revision,actor,reason,decided_at FROM review_decisions
                WHERE evidence_id=%s AND offer_index=%s ORDER BY revision""", (evidence_id, offer_index))
        decisions = cursor.fetchall()
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""SELECT a.name AS origin,b.name AS destination,o.service_day,o.time_kind,
                    o.departure_start,o.departure_end,o.period,o.seats,o.confidence,o.expires_at
                FROM observations o JOIN places a ON a.id=o.origin JOIN places b ON b.id=o.destination
                WHERE o.evidence_id=%s AND o.offer_index=%s""", (evidence_id, offer_index))
        offer = cursor.fetchone()
    item = {key: (str(value) if key in {"evidence_id", "source_id", "subject_ref"} and value else value)
            for key, value in dict(case).items()
            if key not in {"message_id", "subject_ref", "parsed_candidate"}}
    item["case_ref"] = str(case["evidence_id"])
    item["current_consent"] = "active"
    item["evidence_lineage"] = {
        "source_id": str(current["source_id"]) if current else source_id,
        "message_revision": current.get("edit_revision") if current else case["edit_revision"],
        "authorization_revision": current.get("authorization_revision") if current else None,
        "grant_revision": current.get("grant_revision") if current else None,
        "authored_at": current.get("authored_at") if current else None,
        "received_at": current.get("received_at") if current else None,
        "purposes": current.get("purposes") if current else None,
        "effective_at": current.get("effective_at") if current else None,
        "expires_at": current.get("expires_at") if current else None,
    }
    item["current_consent"] = ("active" if current and
                                ("purposes" not in current or "PUBLISH" in (current.get("purposes") or []))
                               else "withdrawn_or_unavailable")
    item["parsed_offer"] = (_safe_parsed_offer(db, case["parsed_candidate"])
                            if item["current_consent"] == "active" and case["state"] == "OPEN"
                            and case["parsed_candidate"] else None)
    if offer and item["current_consent"] == "active" and case["state"] == "OPEN":
        item["parsed_offer"] = {key: (value.isoformat() if hasattr(value, "isoformat") else value)
                                for key, value in dict(offer).items()}
    item["successor_case"] = None
    if case["state"] != "OPEN" and source_id and case["message_id"] and case["subject_ref"]:
        with db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""SELECT evidence_id,offer_index,revision,source_id,subject_ref,edit_revision,
                        parsed_candidate FROM review_cases WHERE source_id=%s AND subject_ref=%s
                        AND message_id=%s AND state='OPEN' AND edit_revision>%s
                        ORDER BY edit_revision DESC,evidence_id,offer_index""",
                           (source_id, case["subject_ref"], case["message_id"], case["edit_revision"] or 0))
            successors = cursor.fetchall()
        successor_ids = [str(row["evidence_id"]) for row in successors]
        successor_metadata = _evidence_metadata(successor_ids)
        item["successor_cases"] = []
        for successor in successors:
            metadata = successor_metadata.get(str(successor["evidence_id"]))
            if (metadata and _in_scope(claims, "REVIEWER", "source", str(metadata["source_id"]))
                    and ("purposes" not in metadata or "PUBLISH" in (metadata.get("purposes") or []))):
                item["successor_cases"].append({
                    "case_ref": str(successor["evidence_id"]),
                    "offer_index": successor["offer_index"],
                    "revision": successor["revision"],
                    "edit_revision": successor["edit_revision"],
                    "parsed_offer": _safe_parsed_offer(db, successor["parsed_candidate"])
                        if successor["parsed_candidate"] else None,
                    "current_consent": "active",
                })
        if len(item["successor_cases"]) == 1:
            item["successor_case"] = item["successor_cases"][0]
    item["decisions"] = [{"revision": row["revision"],
                          "actor_ref": opaque_actor_ref("catalog", str(row["actor"])),
                          "reason": redact_contacts(row["reason"], "[yashirilgan]")[:240],
                          "decided_at": row["decided_at"].isoformat()} for row in decisions]
    return item


def _public_preview(db, claims, payload):
    from .runtime import allowed

    origin, destination = payload.get("origin", ""), payload.get("destination", "")
    if not origin or not destination:
        raise AdminError("invalid")
    trips = search(db, origin, destination, now=datetime.now(timezone.utc), allowed=allowed,
                   service_day=payload.get("date") or None, period=payload.get("period") or None,
                   strict=os.environ.get("SAFARHUB_STRICT_POLICY") == "1", include_evidence_ref=True)
    if not trips:
        return {"status": "available", "trips": []}
    evidence_ids = sorted({trip["evidence_id"] for trip in trips})
    metadata = _visible_evidence(claims, evidence_ids)
    if len(metadata) != len(evidence_ids):
        return {"status": "withheld", "trips": [],
                "message": "Tanlangan ommaviy natijalardan biri ushbu operator doirasida emas."}
    for trip in trips:
        trip.pop("evidence_id", None)
        trip.pop("identity", None)
    return {"status": "available", "trips": trips}


ROUTE_IMPACT_SCAN_LIMIT = 1000


def _route_impact(db, origin, destination, *, proposed_bounds):
    """Count only consented, verified ordered pairs whose real catalog outcome changes."""
    from .runtime import raw_request
    from .catalog import ordering

    origin, destination = str(origin), str(destination)
    rows_by_id = {}
    cursor_trip = cursor_evidence = cursor_offer = None
    scanned, exhausted = 0, False
    while scanned < ROUTE_IMPACT_SCAN_LIMIT:
        page_limit = min(250, ROUTE_IMPACT_SCAN_LIMIT - scanned)
        with db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""SELECT o.trip_id,o.evidence_id,o.offer_index,o.subject_ref,o.origin,o.destination,
                    o.service_day,o.departure_start,o.departure_end,(s.state='VERIFIED') AS subject_verified
                FROM observations o LEFT JOIN subjects s ON s.subject_ref=o.subject_ref
                WHERE o.expires_at>now() AND (
                    (o.origin=%s AND o.destination=%s) OR o.origin=%s OR o.destination=%s
                    OR o.origin=%s OR o.destination=%s OR
                    EXISTS (SELECT 1 FROM observations direct
                        WHERE direct.origin=%s AND direct.destination=%s
                          AND direct.subject_ref=o.subject_ref AND direct.expires_at>now()
                          AND direct.service_day BETWEEN o.service_day-7 AND o.service_day+7))
                  AND (%s::uuid IS NULL OR
                       (o.trip_id,o.evidence_id,o.offer_index)>(%s::uuid,%s::uuid,%s::integer))
                ORDER BY o.trip_id,o.evidence_id,o.offer_index LIMIT %s""",
                (origin, destination, origin, origin, destination, destination, origin, destination,
                 cursor_trip, cursor_trip, cursor_evidence, cursor_offer, page_limit))
            rows = cursor.fetchall()
        if not rows:
            exhausted = True
            break
        allowed = {item["id"] for item in raw_request(
            "/metadata", sorted({str(row["evidence_id"]) for row in rows})).get("evidence", [])}
        for row in rows:
            evidence_id = str(row["evidence_id"])
            if evidence_id in allowed:
                rows_by_id[(str(row["trip_id"]), evidence_id, row["offer_index"])] = row
        cursor_trip, cursor_evidence, cursor_offer = (
            rows[-1]["trip_id"], rows[-1]["evidence_id"], rows[-1]["offer_index"])
        scanned += len(rows)
        if len(rows) < page_limit:
            exhausted = True
            break

    trips = list(rows_by_id.values())
    active_direct_trips = {str(row["trip_id"]) for row in trips
                           if str(row["origin"]) == origin and str(row["destination"]) == destination}
    override = ((origin, destination), proposed_bounds)
    policy_cache = {}
    direct_changes, reposition_changes = set(), set()
    verified = [row for row in trips if row["subject_verified"]]
    for first in verified:
        for later in verified:
            if (first["subject_ref"] != later["subject_ref"] or first["trip_id"] == later["trip_id"]
                    or abs((first["service_day"] - later["service_day"]).days) > 7
                    or not first["departure_start"] or not first["departure_end"]
                    or not later["departure_start"] or not later["departure_end"]
                    or first["departure_start"] >= later["departure_end"]):
                continue
            route_first = (str(first["origin"]) == origin and str(first["destination"]) == destination)
            repositioned = (str(first["destination"]) == origin and str(later["origin"]) == destination)
            if not route_first and not repositioned:
                continue
            current = ordering(db, first, later, policy_cache=policy_cache)
            proposed = ordering(db, first, later, route_policy_override=override,
                                policy_cache=policy_cache)
            if current == proposed:
                continue
            pair = (str(first["trip_id"]), str(later["trip_id"]))
            if route_first:
                direct_changes.add(pair)
            elif repositioned:
                reposition_changes.add(pair)
    return {"affected_active_trips": len(active_direct_trips),
            "direct_impact": len(direct_changes), "reposition_impact": len(reposition_changes),
            "complete": exhausted}


def dispatch(db, path, payload, header):
    route = path
    claims = _context(route, payload, header)
    db.execute("SET LOCAL lock_timeout='2s'")
    if path == "/admin/reviews":
        if not _has_role(claims, "REVIEWER"):
            raise AdminError("scope")
        if payload.get("action") == "detail":
            return _review_detail(db, claims, payload)
        if payload.get("action") == "public_preview":
            return _public_preview(db, claims, payload)
        if payload.get("action") == "decide":
            return _decide(db, claims, payload)
        try:
            after_ref, after_index = payload.get("after", "").split(":", 1) if payload.get("after") else ("", "0")
            after_index = int(after_index)
        except (TypeError, ValueError):
            raise AdminError("invalid") from None
        cases, next_cursor, exhausted = [], None, False
        state_filter = payload.get("state") or None
        cursor_ref, cursor_index = after_ref, after_index
        while len(cases) < 50 and not exhausted:
            with db.cursor(row_factory=dict_row) as cursor:
                cursor.execute("""
                    SELECT evidence_id,offer_index,reason,state,revision FROM review_cases
                    WHERE (%s::text IS NULL OR state=%s)
                      AND (%s::uuid IS NULL OR (evidence_id,offer_index)>(%s::uuid,%s::int))
                    ORDER BY evidence_id,offer_index LIMIT 250
                """, (state_filter, state_filter, cursor_ref or None,
                      cursor_ref or None, cursor_index))
                candidates = cursor.fetchall()
            if len(candidates) < 250:
                exhausted = True
            if not candidates:
                break
            metadata = _visible_evidence(claims, list({str(row["evidence_id"]) for row in candidates}))
            for row in candidates:
                cursor_ref, cursor_index = str(row["evidence_id"]), row["offer_index"]
                if str(row["evidence_id"]) not in metadata:
                    continue
                cases.append({"case_ref": str(row["evidence_id"]), "offer_index": row["offer_index"],
                              "reason": row["reason"], "state": row["state"], "revision": row["revision"]})
                next_cursor = f"{row['evidence_id']}:{row['offer_index']}"
                if len(cases) == 50:
                    break
        return {"cases": cases, "next_cursor": next_cursor if not exhausted or len(cases) == 50 else None}
    if path == "/admin/parsing":
        if not _in_scope(claims, "OPS", "service", "catalog"):
            raise AdminError("scope")
        with db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""SELECT p.attempt_id,p.event_id,p.evidence_id,p.method,p.parser_revision,
                    p.provider,p.model,CASE WHEN p.result='STARTED' AND p.started_at < now()-interval '2 minutes'
                        THEN 'UNKNOWN' ELSE p.result END AS result,
                    p.error_code,p.latency_ms,p.input_tokens,p.output_tokens,p.cost_micros,
                    p.audit_correlation,p.started_at,p.finished_at,
                    EXISTS(SELECT 1 FROM observations o WHERE o.evidence_id=p.evidence_id) AS has_trip,
                    EXISTS(SELECT 1 FROM review_cases r WHERE r.evidence_id=p.evidence_id) AS has_review,
                    (SELECT min(offer_index) FROM review_cases r WHERE r.evidence_id=p.evidence_id AND r.state='OPEN') AS review_offer_index
                FROM parse_attempts p ORDER BY p.started_at DESC LIMIT 250""")
            rows = cursor.fetchall()
        metadata = _visible_evidence(claims, [str(row["evidence_id"]) for row in rows], role="OPS")
        safe = []
        for row in rows:
            if str(row["evidence_id"]) not in metadata:
                continue
            item = dict(row)
            for field in ("attempt_id", "event_id", "evidence_id", "audit_correlation"):
                item[field] = str(item[field])
            for field in ("started_at", "finished_at"):
                item[field] = item[field].isoformat() if item[field] else None
            source_id = metadata[str(row["evidence_id"])]["source_id"]
            item["case_url"] = (f"/reviews?case_ref={item['evidence_id']}&offer_index={row['review_offer_index']}"
                                 if row["review_offer_index"] is not None
                                 and _in_scope(claims, "REVIEWER", "source", source_id) else None)
            item["catalog_url"] = f"/catalog?evidence_id={item['evidence_id']}" if row["has_trip"] else None
            safe.append(item)
        return {"attempts": safe}
    if path == "/admin/operations":
        action = payload.get("action")
        if action == "audit-retention":
            raise AdminError("scope")
        audit_scope = (_in_scope(claims, "AUDITOR", "global", "*")
                       or _in_scope(claims, "AUDITOR", "service", "catalog"))
        if not (_in_scope(claims, "OPS", "service", "catalog")
                or (action == "audit" and audit_scope)):
            raise AdminError("scope")
        if action == "audit":
            global_auditor = _in_scope(claims, "AUDITOR", "global", "*")
            service_auditor = _in_scope(claims, "AUDITOR", "service", "catalog")
            if not (global_auditor or service_auditor):
                raise AdminError("scope")
            try:
                limit = int(payload.get("limit", 200))
            except (TypeError, ValueError):
                raise AdminError("invalid") from None
            if not 1 <= limit <= 200:
                raise AdminError("invalid")
            with db.cursor(row_factory=dict_row) as cursor:
                cursor.execute("""SELECT job_id,event_id,source_id,actor,environment,status,error_code,
                        source_authorization_revision,created_at,finished_at FROM replay_jobs
                    WHERE environment=%s ORDER BY created_at DESC,job_id DESC LIMIT 500""",
                    (claims["environment"],))
                rows = cursor.fetchall()
            events = []
            for row in rows:
                source_visible = global_auditor or (
                    service_auditor and _in_scope(claims, "AUDITOR", "source", row["source_id"])
                )
                if not row["source_id"] or not source_visible:
                    continue
                events.append({
                    "actor_ref": opaque_actor_ref("catalog", row["actor"]),
                    "action": "DLQ_REPLAY", "target_ref": str(row["event_id"]),
                    "reason_code": "OPERATOR_REQUEST", "outcome": row["status"],
                    "source_id": row["source_id"], "job_id": str(row["job_id"]),
                    "source_authorization_revision": row["source_authorization_revision"],
                    "error_code": row["error_code"], "occurred_at": row["created_at"].isoformat(),
                    "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
                })
                if len(events) == limit:
                    break
            return {"actions": events}
        if payload.get("action") == "replay-status":
            from uuid import UUID
            try:
                job_id = str(UUID(payload.get("job_id", "")))
            except (TypeError, ValueError):
                raise AdminError("invalid") from None
            row = db.execute("SELECT job_id,event_id,source_id,status,error_code,created_at,finished_at "
                                 "FROM replay_jobs WHERE job_id=%s AND environment=%s",
                                 (job_id, claims["environment"])).fetchone()
            if not row or not row[2] or not _in_scope(claims, "OPS", "source", row[2]):
                raise AdminError("not_found")
            return {"job_id": str(row[0]), "event_id": str(row[1]), "status": row[3],
                    "error_code": row[4], "created_at": row[5].isoformat(),
                    "finished_at": row[6].isoformat() if row[6] else None}
        if payload.get("action") == "replay":
            from uuid import UUID
            try:
                event_id = str(UUID(payload.get("event_id", "")))
            except (TypeError, ValueError):
                raise AdminError("invalid") from None
            reason, key = payload.get("reason", ""), payload.get("idempotency_key", "")
            if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500 or not key or len(key) > 128:
                raise AdminError("invalid")
            with db.cursor(row_factory=dict_row) as cursor:
                cursor.execute("SELECT envelope FROM dead_letter_events WHERE event_id=%s AND consumer='ta-catalog'",
                               (event_id,))
                saved = cursor.fetchone()
            if not saved:
                raise AdminError("not_found")
            from safarhub_contracts.events import validate_event
            try:
                event = validate_event(saved["envelope"], environment=claims["environment"], consumer_compatible=True)
            except ValueError:
                raise AdminError("invalid") from None
            if event["event_type"] != "raw.message_persisted.v1":
                raise AdminError("conflict")
            evidence_id = event["payload"]["raw_version_id"]
            visible = _visible_evidence(claims, [evidence_id], role="OPS")
            if evidence_id not in visible:
                raise AdminError("not_found")
            source_id = str(visible[evidence_id]["source_id"])
            request_digest = hashlib.sha256(f"ta-catalog|{event_id}|{reason.strip()}".encode()).hexdigest()
            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                           (f"replay-event:{claims['environment']}:{event_id}",))
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                           (f"replay:{claims['environment']}:{claims['principal']}:{key}",))
                existing = db.execute("""SELECT r.job_id,r.status,k.request_digest FROM replay_job_idempotency k
                    JOIN replay_jobs r USING (job_id)
                    WHERE k.actor=%s AND k.environment=%s AND k.idempotency_key=%s FOR UPDATE OF r""",
                    (claims["principal"], claims["environment"], key)).fetchone()
                if existing:
                    if existing[2] != request_digest:
                        raise AdminError("conflict")
                    return {"job_id": str(existing[0]), "status": existing[1], "existing": True,
                            "status_url": f"/api/admin/v1/operations/replay/{existing[0]}"}
                existing = db.execute("""SELECT job_id,status,actor,environment FROM replay_jobs
                    WHERE event_id=%s AND consumer='ta-catalog' AND status IN ('PENDING','RUNNING')
                    FOR UPDATE""", (event_id,)).fetchone()
                if existing:
                    if (existing[2], existing[3]) != (claims["principal"], claims["environment"]):
                        raise AdminError("conflict")
                    db.execute("""INSERT INTO replay_job_idempotency
                        (actor,environment,idempotency_key,job_id,request_digest)
                        VALUES (%s,%s,%s,%s,%s)""",
                        (claims["principal"], claims["environment"], key, existing[0], request_digest))
                    return {"job_id": str(existing[0]), "status": existing[1], "existing": True,
                            "status_url": f"/api/admin/v1/operations/replay/{existing[0]}"}
                job_id = uuid4()
                db.execute("""INSERT INTO replay_jobs(job_id,event_id,consumer,actor,environment,reason,
                    grant_snapshot,source_id,source_authorization_revision,idempotency_key,request_digest,status)
                    VALUES (%s,%s,'ta-catalog',%s,%s,%s,%s,%s,%s,%s,%s,'PENDING')""",
                    (job_id, event_id, claims["principal"], claims["environment"], reason.strip(),
                     Jsonb(claims["grants"]), source_id,
                     visible[evidence_id].get("authorization_revision"), key, request_digest))
                db.execute("""INSERT INTO replay_job_idempotency
                    (actor,environment,idempotency_key,job_id,request_digest)
                    VALUES (%s,%s,%s,%s,%s)""",
                    (claims["principal"], claims["environment"], key, job_id, request_digest))
            return {"job_id": str(job_id), "status": "PENDING", "existing": False,
                    "status_url": f"/api/admin/v1/operations/replay/{job_id}"}
        with db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""SELECT d.event_id,d.failure_reason,d.delivery_attempt,d.recorded_at,
                    j.job_id,j.status,j.error_code,d.envelope->'payload'->>'raw_version_id' AS evidence_id
                FROM dead_letter_events d LEFT JOIN LATERAL (SELECT job_id,status,error_code FROM replay_jobs r
                    WHERE r.event_id=d.event_id AND r.consumer=d.consumer ORDER BY created_at DESC LIMIT 1) j ON true
                WHERE d.consumer='ta-catalog' ORDER BY d.recorded_at DESC LIMIT 200""")
            rows = cursor.fetchall()
        ids = [row["evidence_id"] for row in rows if row["evidence_id"]]
        visible = _visible_evidence(claims, ids, role="OPS")
        safe = []
        for row in rows:
            if row["evidence_id"] not in visible:
                continue
            safe.append({"event_id": str(row["event_id"]), "failure_reason": row["failure_reason"],
                         "delivery_attempt": row["delivery_attempt"], "recorded_at": row["recorded_at"].isoformat(),
                         "job_id": str(row["job_id"]) if row["job_id"] else None,
                         "job_status": row["status"], "error_code": row["error_code"]})
        return {"dead_letters": safe, "metrics": _catalog_ops_metrics(db)}
    if path == "/admin/catalog":
        if payload.get("action") == "evidence":
            evidence_id = payload.get("evidence_id", "")
            try:
                from uuid import UUID
                evidence_id = str(UUID(evidence_id))
            except (ValueError, TypeError):
                raise AdminError("invalid") from None
            if not _in_scope(claims, "OPS", "service", "catalog"):
                raise AdminError("scope")
            metadata = _visible_evidence(claims, [evidence_id], role="OPS")
            if evidence_id not in metadata:
                raise AdminError("not_found")
            with db.cursor(row_factory=dict_row) as cursor:
                cursor.execute("""SELECT a.name AS origin,b.name AS destination,o.service_day AS date,o.time_kind,
                    o.departure_start,o.departure_end,o.period,o.seats,o.confidence,o.expires_at,
                    o.evidence_id,o.offer_index
                    FROM observations o JOIN places a ON a.id=o.origin JOIN places b ON b.id=o.destination
                    WHERE o.evidence_id=%s ORDER BY o.offer_index""", (evidence_id,))
                rows = cursor.fetchall()
            return {"trips": [{key: (value.isoformat() if hasattr(value, "isoformat") else
                                      str(value) if key == "evidence_id" and value is not None else value)
                                for key, value in dict(row).items()} for row in rows]}
        if not _has_role(claims, "REVIEWER"):
            raise AdminError("scope")
        origin, destination = payload.get("origin", ""), payload.get("destination", "")
        if not origin or not destination:
            return {"trips": []}
        def scoped_allowed(ids):
            return set(_visible_evidence(claims, list(ids)))
        window = None
        if payload.get("from") or payload.get("to"):
            try:
                from_value, to_value = datetime.fromisoformat(payload["from"]), datetime.fromisoformat(payload["to"])
                if from_value.tzinfo is None or to_value.tzinfo is None or from_value > to_value:
                    raise ValueError
                window = (from_value, to_value)
            except (KeyError, TypeError, ValueError):
                raise AdminError("invalid") from None
        trips = search(db, origin, destination, now=datetime.now(timezone.utc),
                       allowed=scoped_allowed, service_day=payload.get("date") or None,
                       period=payload.get("period") or None,
                       window=window,
                       limit=50, after=payload.get("after") or None,
                       strict=os.environ.get("SAFARHUB_STRICT_POLICY") == "1")
        for trip in trips:
            trip.pop("identity", None)
        return {"trips": trips, "next_cursor": trips[-1]["trip_id"] if len(trips) == 50 else None}
    if path == "/admin/routes":
        if not _has_role(claims, "ROUTE_EDITOR"):
            raise AdminError("scope")
        if payload.get("action") == "alias":
            if not any(g.get("role") == "ROUTE_EDITOR" and g.get("environment") == claims["environment"]
                       and g.get("scope_type") == "global" and g.get("scope_id") == "*"
                       for g in claims["grants"]):
                raise AdminError("scope")
            name, alias = payload.get("name", ""), payload.get("alias", "")
            reason, key = payload.get("reason", ""), payload.get("idempotency_key", "")
            if (not name or not alias or len(name) > 80 or len(alias) > 80
                    or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500
                    or payload.get("if_match") != '"0"' or not key or len(key) > 128):
                raise AdminError("invalid")
            digest = hashlib.sha256(json.dumps(
                {"name": name, "alias": alias, "reason": reason.strip()},
                sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                           (f"place-admin:{claims['environment']}:{claims['principal']}:{key}",))
                prior = db.execute("SELECT request_digest,response FROM place_admin_idempotency "
                                   "WHERE actor=%s AND environment=%s AND idempotency_key=%s",
                                   (claims["principal"], claims["environment"], key)).fetchone()
                if prior:
                    if prior[0] != digest:
                        raise AdminError("conflict")
                    return prior[1]
                try:
                    place_id = add_place(db, name, alias)
                except ValueError as error:
                    raise AdminError("conflict" if str(error) == "alias_conflict" else "invalid") from None
                response = {"place_id": str(place_id), "name": name, "alias": alias}
                db.execute("INSERT INTO place_admin_idempotency(actor,environment,idempotency_key,"
                           "request_digest,response,reason) VALUES (%s,%s,%s,%s,%s,%s)",
                           (claims["principal"], claims["environment"], key, digest,
                            json.dumps(response), reason.strip()))
                return response
        if payload.get("action") == "alias_repair":
            if not any(g.get("role") == "ROUTE_EDITOR" and g.get("environment") == claims["environment"]
                       and g.get("scope_type") == "global" and g.get("scope_id") == "*"
                       for g in claims["grants"]):
                raise AdminError("scope")
            alias = payload.get("alias", "")
            reason, key = payload.get("reason", ""), payload.get("idempotency_key", "")
            try:
                from uuid import UUID
                place_id = UUID(payload.get("place_id", ""))
            except (TypeError, ValueError):
                raise AdminError("invalid") from None
            alias_key = normalized(alias) if isinstance(alias, str) else ""
            if (not place_id or not alias_key or len(alias_key) > 80
                    or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500
                    or not isinstance(payload.get("if_match"), str) or not key or len(key) > 128):
                raise AdminError("invalid")
            expected_hash = payload["if_match"].strip('"')
            digest = hashlib.sha256(json.dumps(
                {"action": "alias_repair", "place_id": str(place_id), "alias": alias_key,
                 "reason": reason.strip(), "mapping_hash": expected_hash},
                sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                           (f"place-admin:{claims['environment']}:{claims['principal']}:{key}",))
                prior = db.execute("SELECT request_digest,response FROM place_admin_idempotency "
                                   "WHERE actor=%s AND environment=%s AND idempotency_key=%s",
                                   (claims["principal"], claims["environment"], key)).fetchone()
                if prior:
                    if prior[0] != digest:
                        raise AdminError("conflict")
                    return prior[1]
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                           (f"place-alias:{alias_key}",))
                mapping = sorted(str(row[0]) for row in db.execute(
                    "SELECT place_id FROM place_aliases WHERE alias=%s ORDER BY place_id", (alias_key,)).fetchall())
                current_hash = hashlib.sha256(json.dumps(mapping, separators=(",", ":")).encode()).hexdigest()
                if len(mapping) < 2 or str(place_id) not in mapping or current_hash != expected_hash:
                    raise AdminError("stale", {"current_mapping_hash": current_hash})
                name = db.execute("SELECT name FROM places WHERE id=%s", (place_id,)).fetchone()
                if not name:
                    raise AdminError("invalid")
                db.execute("SELECT catalog.repair_place_alias(%s,%s)", (alias_key, place_id))
                response = {"place_id": str(place_id), "name": name[0], "alias": alias_key,
                            "repaired": True}
                db.execute("INSERT INTO place_admin_idempotency(actor,environment,idempotency_key,"
                           "request_digest,response,reason) VALUES (%s,%s,%s,%s,%s,%s)",
                           (claims["principal"], claims["environment"], key, digest,
                            json.dumps(response), reason.strip()))
                return response
        if payload.get("action") in {"preview", "update"}:
            origin, destination = payload.get("origin", ""), payload.get("destination", "")
            try:
                minimum, maximum, buffer = validate_route_policy(
                    int(payload.get("minimum_minutes", "")), int(payload.get("maximum_minutes", "")),
                    int(payload.get("buffer_minutes", "")),
                )
            except (TypeError, ValueError):
                raise AdminError("invalid") from None
            first, last = resolve_place(db, origin), resolve_place(db, destination)
            if not first or not last or first == last:
                raise AdminError("invalid")
            route_scope = f"{first}:{last}"
            if not _in_scope(claims, "ROUTE_EDITOR", "route", route_scope):
                raise AdminError("scope")
            current = db.execute("SELECT revision FROM route_policies WHERE origin=%s AND destination=%s",
                                 (first, last)).fetchone()
            revision = current[0] if current else 0
            if payload["action"] == "preview":
                return {"revision": revision,
                        **_route_impact(db, first, last, proposed_bounds=(minimum, maximum, buffer)),
                        "mode": "STRICT" if os.environ.get("SAFARHUB_STRICT_POLICY") == "1" else "PERMISSIVE",
                        "bounds": {"minimum_minutes": minimum, "maximum_minutes": maximum,
                                   "buffer_minutes": buffer}}
            affected = _active_route_trips(db, first, last)
            reason = payload.get("reason", "")
            key = payload.get("idempotency_key", "")
            if (not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500
                    or not isinstance(key, str) or not 1 <= len(key) <= 128):
                raise AdminError("invalid")
            try:
                expected_revision = int(payload.get("if_match", "").strip('"'))
                if str(expected_revision) != payload.get("if_match", "").strip('"'):
                    raise ValueError
            except (TypeError, ValueError):
                raise AdminError("invalid") from None
            try:
                updated = set_route_policy(
                    db, origin, destination, minimum, maximum, buffer, resolved=(first, last),
                    environment=claims["environment"], actor=claims["principal"],
                    reason=reason.strip(), idempotency_key=key, expected_revision=expected_revision,
                )
            except ValueError as error:
                stale = str(error).partition(":")
                if stale[0] == "stale_revision":
                    raise AdminError("stale", {"current_revision": int(stale[2])}) from None
                raise AdminError("conflict" if str(error) == "idempotency_conflict" else "invalid") from None
            return {**updated, "affected_active_trips": affected, "status": "PENDING"}
        try:
            after_origin, after_destination = payload.get("after", "").split(":", 1) if payload.get("after") else ("", "")
            if after_origin:
                from uuid import UUID
                UUID(after_origin)
                UUID(after_destination)
        except (TypeError, ValueError):
            raise AdminError("invalid") from None
        routes, next_cursor, exhausted = [], None, False
        cursor_origin, cursor_destination = after_origin, after_destination
        while len(routes) < 100 and not exhausted:
          with db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""
                SELECT p.origin AS origin_id,p.destination AS destination_id,
                       a.name AS origin,b.name AS destination,p.min_minutes AS minimum_minutes,
                       p.max_minutes AS maximum_minutes,p.buffer_minutes,p.revision,
                       COALESCE(o.status,'COMPLETE') AS status,
                       CASE WHEN o.status='COMPLETE' THEN o.completed_at ELSE NULL END AS effective_at,
                       o.actor AS provenance_actor,
                       o.reason AS provenance_reason,COALESCE(o.assessment,'{}'::jsonb) AS assessment
                FROM route_policies p JOIN places a ON a.id=p.origin JOIN places b ON b.id=p.destination
                LEFT JOIN LATERAL (SELECT status,requested_at,completed_at,actor,reason,assessment FROM route_policy_outbox x
                    WHERE x.origin=p.origin AND x.destination=p.destination
                    ORDER BY revision DESC,requested_at DESC LIMIT 1) o ON true
                WHERE (%s::uuid IS NULL OR (p.origin,p.destination)>(%s::uuid,%s::uuid))
                ORDER BY p.origin,p.destination LIMIT 250
            """, (cursor_origin or None, cursor_origin or None, cursor_destination or None))
            rows = cursor.fetchall()
          if len(rows) < 250:
            exhausted = True
          for row in rows:
            cursor_origin, cursor_destination = str(row["origin_id"]), str(row["destination_id"])
            if not _in_scope(claims, "ROUTE_EDITOR", "route", f"{cursor_origin}:{cursor_destination}"):
                continue
            assessment = row["assessment"] or {}
            impact = row["assessment"] if isinstance(row["assessment"], dict) else {}
            routes.append({key: row[key] for key in ("origin", "destination", "minimum_minutes", "maximum_minutes",
                                                      "buffer_minutes", "revision", "status")})
            routes[-1].update({"effective_at": row["effective_at"].isoformat() if row["effective_at"] else None,
                               "mode": "STRICT" if os.environ.get("SAFARHUB_STRICT_POLICY") == "1" else "PERMISSIVE",
                               "provenance_actor": opaque_actor_ref("catalog", row["provenance_actor"])
                                   if row["provenance_actor"] else "legacy",
                                   "provenance_reason": redact_contacts(row["provenance_reason"] or "legacy", "[redacted]")[:160],
                               "direct_impact": impact.get("direct_impact"),
                               "reposition_impact": impact.get("reposition_impact"),
                               "recheck_assessment": assessment})
            next_cursor = f"{cursor_origin}:{cursor_destination}"
            if len(routes) == 100:
                break
        conflicts = []
        if any(g.get("role") == "ROUTE_EDITOR" and g.get("environment") == claims["environment"]
               and g.get("scope_type") == "global" and g.get("scope_id") == "*"
               for g in claims["grants"]):
            with db.cursor(row_factory=dict_row) as cursor:
                cursor.execute("""SELECT aliases.alias,
                    jsonb_agg(jsonb_build_object('name',places.name,'place_id',places.id::text)
                              ORDER BY places.id) AS candidates,
                    array_agg(places.id::text ORDER BY places.id) AS place_ids
                    FROM place_aliases aliases JOIN places ON places.id=aliases.place_id
                    GROUP BY aliases.alias HAVING count(DISTINCT aliases.place_id)>1
                    ORDER BY aliases.alias LIMIT 100""")
                conflicts = [{"alias": row["alias"],
                              "candidates": row["candidates"],
                              "mapping_hash": hashlib.sha256(json.dumps(
                                  row["place_ids"], separators=(",", ":")).encode()).hexdigest()}
                             for row in cursor.fetchall()]
        return {"routes": routes, "alias_conflicts": conflicts,
                "next_cursor": next_cursor if len(routes) == 100 else None}
    raise AdminError("invalid")


def _catalog_ops_metrics(db):
    from .runtime_state import BROKER_READY
    import os
    dlq = db.execute("SELECT count(*) FROM dead_letter_events WHERE consumer='ta-catalog'").fetchone()[0]
    pending = db.execute("""SELECT COALESCE(extract(epoch FROM now()-min(requested_at))::bigint,0)
        FROM route_policy_outbox WHERE status IN ('PENDING','RUNNING')""").fetchone()[0]
    backlog = None
    consumers = dlq_backlog = None
    try:
        from safarhub_contracts.broker import connect_broker
        with connect_broker("catalog", os.environ.get("SAFARHUB_ENV", "dev")) as broker:
            channel = broker.channel()
            stats = channel.queue_declare(queue="ta.catalog.events.q", passive=True).method
            dlq_stats = channel.queue_declare(queue="ta.catalog.events.q.dlq", passive=True).method
            backlog, consumers = stats.message_count, stats.consumer_count
            dlq_backlog = dlq_stats.message_count
    except Exception:
        pass
    return {"service_healthy": BROKER_READY.is_set(), "outbox_oldest_seconds": int(pending or 0),
            "queue_backlog": backlog, "consumer_count": consumers,
            "dead_letter_queue_backlog": dlq_backlog, "dead_letter_count": int(dlq or 0)}


def _active_route_trips(db, origin, destination):
    from .runtime import raw_request

    visible_trips, cursor_trip, cursor_evidence = set(), None, None
    while True:
        rows = db.execute("""
            SELECT trip_id,evidence_id FROM observations
            WHERE origin=%s AND destination=%s AND expires_at>now()
              AND (%s::uuid IS NULL OR trip_id>%s::uuid OR
                   (trip_id=%s::uuid AND evidence_id>%s::uuid))
            ORDER BY trip_id,evidence_id LIMIT 500
        """, (origin, destination, cursor_trip, cursor_trip, cursor_trip, cursor_evidence)).fetchall()
        if not rows:
            break
        active = {row["id"] for row in raw_request("/metadata", [str(item[1]) for item in rows]).get("evidence", [])}
        visible_trips.update(str(trip_id) for trip_id, evidence_id in rows if str(evidence_id) in active)
        cursor_trip, cursor_evidence = rows[-1]
        if len(rows) < 500:
            break
    return len(visible_trips)


def _decide(db, claims, payload):
    required = {"case_ref", "offer_index", "revision", "reason", "state"}
    if not required.issubset(payload):
        raise AdminError("invalid")
    try:
        evidence_id = str(payload["case_ref"])
        offer_index = int(payload["offer_index"])
        revision = int(payload["revision"])
        reason = payload["reason"]
        state = payload["state"]
        if not reason or not 3 <= len(reason.strip()) <= 500:
            raise ValueError
    except (TypeError, ValueError):
        raise AdminError("invalid") from None
    if (payload.get("if_match") != f'"{revision}"'
            or not payload.get("idempotency_key")
            or len(payload["idempotency_key"]) > 128):
        raise AdminError("stale")
    from .runtime import raw_request
    case = db.execute("SELECT revision,source_id FROM review_cases WHERE evidence_id=%s AND offer_index=%s",
                      (evidence_id, offer_index)).fetchone()
    if not case:
        raise AdminError("not_found")
    prior = raw_request("/evidence", [evidence_id]).get("evidence")
    if not prior:
        if not case[1] or not _in_scope(claims, "REVIEWER", "source", str(case[1])):
            raise AdminError("not_found")
        raise AdminError("stale")
    if not _in_scope(claims, "REVIEWER", "source", prior["scope"]):
        raise AdminError("not_found")
    if case[1] and str(case[1]) != prior["scope"]:
        raise AdminError("not_found")
    offer = None
    if state == "RESOLVED":
        origin, destination = payload.get("origin", ""), payload.get("destination", "")
        if not origin or not destination:
            raise AdminError("invalid")
        offer = Offer(origin, destination, payload.get("when") or None,
                      int(payload["seats"]) if payload.get("seats") else None, 0, len(prior["text"]))
    key = payload.get("idempotency_key", "")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                   (f"review-idempotency:{claims['environment']}:{claims['principal']}:{key}",))
        saved = db.execute("SELECT request_digest,response FROM review_idempotency "
                           "WHERE actor=%s AND environment=%s AND idempotency_key=%s",
                           (claims["principal"], claims["environment"], key)).fetchone()
        if saved:
            if saved[0] != digest:
                raise AdminError("conflict")
            return saved[1]
        current = db.execute("SELECT revision,state FROM review_cases WHERE evidence_id=%s AND offer_index=%s",
                             (evidence_id, offer_index)).fetchone()
        if not current or current[0] != revision:
            raise AdminError("stale")
        if current[1] != "OPEN":
            raise AdminError("conflict")
        valid = decide_review(
            db, evidence_id, offer_index, revision, claims["principal"], reason, state,
            evidence=prior, active_evidence=lambda: raw_request("/evidence", [evidence_id])["evidence"],
            environment=claims["environment"], offer=offer,
        )
        if not valid:
            raise AdminError("stale")
        response = {"case_ref": evidence_id, "state": state, "revision": revision + 1}
        db.execute("INSERT INTO review_idempotency(actor,environment,idempotency_key,request_digest,response) "
                   "VALUES (%s,%s,%s,%s,%s)", (claims["principal"], claims["environment"], key, digest,
                                               json.dumps(response)))
        return response
