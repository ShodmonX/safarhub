from datetime import datetime, timezone
from hashlib import sha256
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .dedup import normalized
from .extract import extract
from .scheduling import evaluate_pair
from .time import resolve_time
from safarhub_contracts.admin_fence import lock_message, lock_subject


def add_place(db, name, alias=None):
    key = normalized(name)
    if not key or len(key) > 80:
        raise ValueError("Invalid place name")
    alias_key = normalized(alias or name)
    if not alias_key or len(alias_key) > 80:
        raise ValueError("Invalid place alias")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"place-alias:{alias_key}",))
    existing = db.execute("SELECT place_id FROM place_aliases WHERE alias=%s", (alias_key,)).fetchall()
    place_id = uuid5(NAMESPACE_URL, f"safarhub:place:{key}")
    if existing and any(row[0] != place_id for row in existing):
        raise ValueError("alias_conflict")
    db.execute("INSERT INTO places VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (place_id, name, key))
    db.execute("INSERT INTO place_aliases VALUES (%s, %s) ON CONFLICT DO NOTHING", (alias_key, place_id))
    return place_id


def resolve_place(db, name):
    matches = db.execute("SELECT place_id FROM place_aliases WHERE alias = %s",
                         (normalized(name),)).fetchall()
    return matches[0][0] if len(matches) == 1 else None


def validate_route_policy(minimum, maximum, buffer):
    if (type(minimum) is not int or type(maximum) is not int or type(buffer) is not int
            or not 0 < minimum <= maximum <= 10080 or not 0 <= buffer <= 1440):
        raise ValueError("invalid_route_bounds")
    return minimum, maximum, buffer


def set_route_policy(db, origin, destination, minimum, maximum, buffer, *, environment="dev",
                     actor="cli", reason="policy_update", idempotency_key="", expected_revision=None,
                     resolved=None):
    minimum, maximum, buffer = validate_route_policy(minimum, maximum, buffer)
    first, last = resolved if resolved is not None else (resolve_place(db, origin), resolve_place(db, destination))
    if resolved is not None:
        found = db.execute("SELECT count(*) FROM places WHERE id=ANY(%s::uuid[])", ([first, last],)).fetchone()[0]
        if found != 2:
            raise ValueError("invalid_route")
    if not first or not last or first == last:
        raise ValueError("invalid_route")
    request_digest = sha256(f"{environment}|{first}|{last}|{minimum}|{maximum}|{buffer}|{reason}|{expected_revision}".encode()).hexdigest()
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='2s'")
        if idempotency_key:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"route-idempotency:{environment}:{actor}:{idempotency_key}",))
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                   (f"route-policy:{first}:{last}",))
        if idempotency_key:
            replay = db.execute("SELECT request_digest,response FROM route_policy_outbox WHERE "
                                "environment=%s AND actor=%s AND idempotency_key=%s",
                                (environment, actor, idempotency_key)).fetchone()
            if replay:
                if replay[0] != request_digest:
                    raise ValueError("idempotency_conflict")
                return replay[1]
        previous = db.execute("SELECT revision FROM route_policies WHERE origin=%s AND destination=%s",
                              (first, last)).fetchone()
        current_revision = previous[0] if previous else 0
        if expected_revision is not None and current_revision != expected_revision:
            raise ValueError(f"stale_revision:{current_revision}")
        revision = previous[0] + 1 if previous else 1
        db.execute("""
            INSERT INTO route_policies VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (origin,destination) DO UPDATE SET min_minutes=excluded.min_minutes,
                max_minutes=excluded.max_minutes,buffer_minutes=excluded.buffer_minutes,
                revision=excluded.revision
        """, (first, last, minimum, maximum, buffer, revision))
        db.execute("UPDATE route_review_tasks SET resolved_at=now() WHERE origin=%s AND destination=%s",
                   (first, last))
        event_id = uuid4()
        response = {"origin_id": str(first), "destination_id": str(last), "revision": revision,
                    "event_id": str(event_id), "status": "PENDING"}
        db.execute("""
            INSERT INTO route_policy_outbox(event_id,environment,origin,destination,actor,reason,
                idempotency_key,request_digest,response,revision)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (event_id, environment, first, last, actor, reason, idempotency_key, request_digest,
              Jsonb(response), revision))
        return response


def lock_evidence(db, evidence_id):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(evidence_id),))


def withdraw(db, evidence_id):
    with db.transaction():
        lock_evidence(db, evidence_id)
        db.execute("INSERT INTO withdrawals VALUES (%s) ON CONFLICT DO NOTHING", (evidence_id,))
        db.execute("DELETE FROM observations WHERE evidence_id = %s", (evidence_id,))
        db.execute("UPDATE review_cases SET parsed_candidate=NULL WHERE evidence_id=%s", (evidence_id,))


def process_evidence(db, evidence_id, evidence, *, offers=None, first_index=0, environment="dev",
                     current_gate=None):
    authored_at = datetime.fromisoformat(evidence["authored_at"])
    received_at = datetime.fromisoformat(evidence["received_at"])
    with db.transaction():
        if evidence.get("message_id") and evidence.get("scope") and evidence.get("subject_ref"):
            lock_subject(db, environment, evidence["scope"], evidence["subject_ref"])
            lock_message(db, environment, evidence["scope"], evidence["message_id"])
        lock_evidence(db, evidence_id)
        if current_gate is not None and not current_gate():
            return None
        if db.execute("SELECT 1 FROM withdrawals WHERE evidence_id = %s", (evidence_id,)).fetchone():
            return 0

        if (evidence.get("message_id") and evidence.get("scope") and evidence.get("subject_ref")
                and type(evidence.get("edit_revision")) is int):
            superseded = db.execute("""
                UPDATE review_cases SET state='SUPERSEDED',reason='SUPERSEDED_BY_EDIT',revision=revision+1
                WHERE source_id=%s AND subject_ref=%s AND message_id=%s AND state='OPEN'
                  AND edit_revision<%s RETURNING evidence_id,offer_index,revision
            """, (evidence["scope"], evidence["subject_ref"], evidence["message_id"],
                  evidence["edit_revision"])).fetchall()
            for prior_id, prior_index, revision in superseded:
                db.execute("""
                    INSERT INTO review_decisions(decision_id,evidence_id,offer_index,revision,actor,reason)
                    VALUES (%s,%s,%s,%s,'system:edit','Superseded by a newer message edit')
                """, (uuid4(), prior_id, prior_index, revision))

        count = 0
        selected = offers if offers is not None else extract(evidence["text"])
        for index, offer in enumerate(selected, start=first_index):
            origin = resolve_place(db, offer.origin) if offer.origin else None
            destination = resolve_place(db, offer.destination) if offer.destination else None
            if offer.needs_review or origin is None or destination is None or origin == destination:
                from .extract import redact_contacts
                resolved = resolve_time(offer.when or None, authored_at, evidence["timezone"],
                                        received_at=received_at)
                safe_place = lambda value: (" ".join(redact_contacts(value or "", "[yashirilgan]").split())[:80]
                                             or None)
                candidate = {
                    "origin": safe_place(offer.origin),
                    "destination": safe_place(offer.destination),
                    "time_kind": resolved.kind,
                    "service_day": resolved.service_date.isoformat(),
                    "departure_start": resolved.start.isoformat() if resolved.start else None,
                    "departure_end": resolved.end.isoformat() if resolved.end else None,
                    "period": resolved.period,
                    "time_candidates": [item.isoformat() for item in resolved.candidates],
                    "time_confidence": resolved.confidence,
                    "seats": offer.seats,
                }
                db.execute("""
                    INSERT INTO review_cases (evidence_id,offer_index,reason,source_id,subject_ref,message_id,
                      edit_revision,parsed_candidate)
                    VALUES (%s,%s,'UNRESOLVED_OFFER',%s,%s,%s,%s,%s)
                    ON CONFLICT (evidence_id,offer_index) DO UPDATE SET parsed_candidate=excluded.parsed_candidate
                    WHERE review_cases.state='OPEN'
                """, (evidence_id, index, evidence["scope"], evidence["subject_ref"],
                      evidence.get("message_id"), evidence.get("edit_revision"), Jsonb(candidate)))
                continue

            db.execute("""
                INSERT INTO route_review_tasks (origin,destination)
                SELECT %s::uuid, %s::uuid
                WHERE NOT EXISTS (SELECT 1 FROM route_policies WHERE origin=%s AND destination=%s)
                ON CONFLICT DO NOTHING
            """, (origin, destination, origin, destination))

            resolved = resolve_time(offer.when, authored_at, evidence["timezone"], received_at=received_at)
            start = resolved.start.astimezone(timezone.utc).isoformat() if resolved.start else resolved.period
            end = resolved.end.astimezone(timezone.utc).isoformat() if resolved.end else ""
            scope = evidence["scope"] if resolved.kind == "PERIOD" else ""
            signature = f"{evidence['subject_ref']}:{origin}:{destination}:{resolved.service_date}:{start}:{end}:{scope}"
            if resolved.kind == "UNKNOWN":
                signature += f":{evidence_id}:{index}"
            trip_id = uuid5(NAMESPACE_URL, f"safarhub:trip:{signature}")
            cursor = db.execute("""
                INSERT INTO observations
                  (evidence_id, offer_index, trip_id, subject_ref, origin, destination, time_kind,
                   confidence, service_day, departure_start, departure_end, period, seats, authored_at, expires_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING
            """, (evidence_id, index, trip_id, evidence["subject_ref"], origin, destination, resolved.kind,
                  resolved.confidence, resolved.service_date, resolved.start, resolved.end,
                  resolved.period, offer.seats, authored_at, resolved.expires_at))
            count += cursor.rowcount
        return count


def search(db, origin, destination, *, now, allowed, service_day=None, period=None, window=None,
           limit=20, after=None, strict=False, include_evidence_ref=False):
    origin_id = resolve_place(db, origin)
    destination_id = resolve_place(db, destination)
    if origin_id is None or destination_id is None:
        return []
    limit = min(max(limit, 1), 50)
    earliest, latest = window if window else (None, None)
    visible = {}
    page_cursor = None
    with db.cursor(row_factory=dict_row) as cursor:
        while len(visible) < limit:
            cursor.execute("""
            SELECT o.*, origin.name AS origin_name, destination.name AS destination_name,
                   policy.revision AS policy_revision, latest.status AS policy_status,
                   latest.revision AS checked_revision, subjects.state AS identity_state
            FROM observations AS o
            JOIN places AS origin ON origin.id=o.origin
            JOIN places AS destination ON destination.id=o.destination
            LEFT JOIN subjects ON subjects.subject_ref=o.subject_ref
            LEFT JOIN route_policies AS policy ON (policy.origin,policy.destination)=(o.origin,o.destination)
            LEFT JOIN LATERAL (SELECT status,revision FROM route_policy_outbox x
                WHERE x.origin=o.origin AND x.destination=o.destination
                ORDER BY revision DESC,requested_at DESC LIMIT 1) latest ON true
            WHERE o.origin=%s AND o.destination=%s AND o.expires_at>%s
              AND (%s::date IS NULL OR o.service_day=%s::date)
              AND (%s::text IS NULL OR o.period=%s)
              AND (%s::timestamptz IS NULL OR
                   (o.departure_end >= %s::timestamptz AND o.departure_start <= %s::timestamptz))
              AND (%s::uuid IS NULL OR o.trip_id>%s::uuid)
              AND (%s::uuid IS NULL OR o.trip_id>%s::uuid OR
                   (o.trip_id=%s::uuid AND (o.authored_at<%s::timestamptz OR
                    (o.authored_at=%s::timestamptz AND o.evidence_id>%s::uuid))))
              AND COALESCE(subjects.state,'UNVERIFIED')<>'SUSPICIOUS'
              AND (NOT %s OR (policy.revision IS NOT NULL AND
                   (latest.revision IS NULL OR (latest.status='COMPLETE' AND latest.revision=policy.revision))))
            ORDER BY o.trip_id, o.authored_at DESC, o.evidence_id
            LIMIT 500
            """, (origin_id, destination_id, now, service_day, service_day, period, period,
                  earliest, earliest, latest, after, after,
                  page_cursor["trip_id"] if page_cursor else None,
                  page_cursor["trip_id"] if page_cursor else None,
                  page_cursor["trip_id"] if page_cursor else None,
                  page_cursor["authored_at"] if page_cursor else None,
                  page_cursor["authored_at"] if page_cursor else None,
                  page_cursor["evidence_id"] if page_cursor else None, strict))
            rows = cursor.fetchall()
            if not rows:
                break
            current = allowed({str(row["evidence_id"]) for row in rows})
            for row in rows:
                reference = str(row["evidence_id"])
                trip = str(row["trip_id"])
                if reference not in current or trip in visible:
                    continue
                assessment = assess(db, row, allowed)
                if assessment == "INFEASIBLE":
                    continue
                visible[trip] = {
                    "trip_id": trip, "origin": row["origin_name"], "destination": row["destination_name"],
                    "date": row["service_day"].isoformat(), "time_kind": row["time_kind"],
                    "departure": row["departure_start"].isoformat() if row["departure_start"] else None,
                    "departure_end": row["departure_end"].isoformat() if row["departure_end"] else None,
                    "period": row["period"], "confidence": row["confidence"], "seats": row["seats"],
                    "schedule": assessment, "identity": row["identity_state"] or "UNVERIFIED",
                    "expires_at": row["expires_at"].isoformat(),
                }
                if include_evidence_ref:
                    visible[trip]["evidence_id"] = reference
                if len(visible) == limit:
                    break
            page_cursor = rows[-1]
            if len(rows) < 500:
                break
    return list(visible.values())


def assess(db, row, allowed):
    if row["identity_state"] != "VERIFIED" or row["departure_start"] is None:
        return "INDETERMINATE"
    with db.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            SELECT evidence_id,origin,destination,departure_start,departure_end,time_kind
            FROM observations
            WHERE subject_ref=%s AND trip_id<>%s
              AND service_day BETWEEN %s::date-7 AND %s::date+7
            LIMIT 500
        """, (row["subject_ref"], row["trip_id"], row["service_day"], row["service_day"]))
        others = cursor.fetchall()
    active = allowed({str(other["evidence_id"]) for other in others})
    known = row["policy_revision"] is not None
    for other in others:
        if str(other["evidence_id"]) not in active:
            continue
        outcomes = [ordering(db, row, other), ordering(db, other, row)]
        if all(outcome == "INFEASIBLE" for outcome in outcomes):
            return "INFEASIBLE"
        known = known and "FEASIBLE" in outcomes
    return "FEASIBLE" if known else "INDETERMINATE"


def recheck_policy_outbox(db, allowed, *, limit=10):
    processed = 0
    for _ in range(limit):
        lease_token = uuid4()
        with db.transaction():
            job = db.execute("""
                SELECT event_id,origin,destination,revision FROM route_policy_outbox
                WHERE status='PENDING' OR (status='RUNNING' AND lease_until<now())
                ORDER BY requested_at LIMIT 1 FOR UPDATE SKIP LOCKED
            """).fetchone()
            if not job:
                break
            event_id, origin, destination, revision = job
            db.execute("""UPDATE route_policy_outbox SET status='RUNNING',lease_token=%s,
                        lease_until=now()+interval '60 seconds' WHERE event_id=%s""",
                       (lease_token, event_id))
        while True:
            with db.transaction():
                job = db.execute("""
                    SELECT origin,destination,revision,progress_trip,progress_authored_at,
                           progress_evidence,assessment FROM route_policy_outbox
                    WHERE event_id=%s AND status='RUNNING' AND lease_token=%s FOR UPDATE
                """, (event_id, lease_token)).fetchone()
                if not job:
                    break
                origin, destination, revision, cursor_trip, cursor_time, cursor_evidence, assessment = job
                current = db.execute("SELECT revision FROM route_policies WHERE origin=%s AND destination=%s",
                                     (origin, destination)).fetchone()
                if not current or current[0] != revision:
                    db.execute("""UPDATE route_policy_outbox SET status='COMPLETE',completed_at=now(),
                                lease_token=NULL,lease_until=NULL WHERE event_id=%s""", (event_id,))
                    processed += 1
                    break
                with db.cursor(row_factory=dict_row) as cursor:
                    cursor.execute("""
                        SELECT o.*,p.revision AS policy_revision,s.state AS identity_state
                        FROM observations o LEFT JOIN route_policies p
                          ON (p.origin,p.destination)=(o.origin,o.destination)
                        LEFT JOIN subjects s USING(subject_ref)
                        WHERE o.origin=%s AND o.destination=%s AND o.expires_at>now()
                          AND (%s::uuid IS NULL OR o.trip_id>%s::uuid OR
                            (o.trip_id=%s::uuid AND (o.authored_at<%s::timestamptz OR
                              (o.authored_at=%s::timestamptz AND o.evidence_id>%s::uuid))))
                        ORDER BY o.trip_id,o.authored_at DESC,o.evidence_id LIMIT 500
                    """, (origin, destination, cursor_trip, cursor_trip, cursor_trip,
                          cursor_time, cursor_time, cursor_evidence))
                    candidates = cursor.fetchall()
                if not candidates:
                    db.execute("""UPDATE route_policy_outbox SET status='COMPLETE',completed_at=now(),
                                lease_token=NULL,lease_until=NULL WHERE event_id=%s""", (event_id,))
                    processed += 1
                    break
                active = allowed({str(row["evidence_id"]) for row in candidates})
                counts = dict(assessment)
                for row in candidates:
                    if str(row["evidence_id"]) not in active:
                        continue
                    result = assess(db, row, allowed)
                    counts["processed"] += 1
                    counts[result.lower()] = counts.get(result.lower(), 0) + 1
                last = candidates[-1]
                db.execute("""
                    UPDATE route_policy_outbox SET assessment=%s,progress_trip=%s,
                      progress_authored_at=%s,progress_evidence=%s,lease_until=now()+interval '60 seconds'
                    WHERE event_id=%s AND lease_token=%s
                """, (Jsonb(counts), last["trip_id"], last["authored_at"], last["evidence_id"],
                      event_id, lease_token))
    return processed


def ordering(db, first, later, *, route_policy_override=None, policy_cache=None):
    first_bounds = SimpleNamespace(start=first["departure_start"], end=first["departure_end"])
    later_bounds = SimpleNamespace(start=later["departure_start"], end=later["departure_end"])
    if not first_bounds.start or not later_bounds.end:
        return "INDETERMINATE"
    if first_bounds.start >= later_bounds.end:
        return "INFEASIBLE"
    override_route, override_bounds = route_policy_override or (None, None)
    policy_cache = {} if policy_cache is None else policy_cache
    if override_route is not None:
        override_route = tuple(str(value) for value in override_route)
    if (str(first["origin"]), str(first["destination"])) == override_route:
        travel = (override_bounds[0] + override_bounds[2], override_bounds[1] + override_bounds[2])
    else:
        travel_key = ("travel", str(first["origin"]), str(first["destination"]))
        if travel_key not in policy_cache:
            policy_cache[travel_key] = db.execute("""
                SELECT min_minutes + buffer_minutes,max_minutes + buffer_minutes
                FROM route_policies WHERE origin=%s AND destination=%s
            """, (first["origin"], first["destination"])).fetchone()
        travel = policy_cache[travel_key]
    if first["destination"] == later["origin"]:
        reposition = (0, 0)
    else:
        if (str(first["destination"]), str(later["origin"])) == override_route:
            reposition = override_bounds[:2]
        else:
            reposition_key = ("reposition", str(first["destination"]), str(later["origin"]))
            if reposition_key not in policy_cache:
                policy_cache[reposition_key] = db.execute("""
                    SELECT min_minutes,max_minutes FROM route_policies WHERE origin=%s AND destination=%s
                """, (first["destination"], later["origin"])).fetchone()
            reposition = policy_cache[reposition_key]
    minutes = tuple(a + b for a, b in zip(travel, reposition)) if travel and reposition else None
    return evaluate_pair(first_bounds, later_bounds, minutes)


def record_review(db, evidence_id, offer_index, expected_revision, actor, reason, state):
    if (state not in {"REJECTED", "RESOLVED"} or not actor
            or not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500):
        raise ValueError("Invalid review")
    with db.transaction():
        updated = db.execute("""
            UPDATE review_cases SET revision=revision+1, state=%s
            WHERE evidence_id=%s AND offer_index=%s AND revision=%s AND state='OPEN' RETURNING revision
        """, (state, evidence_id, offer_index, expected_revision)).fetchone()
        if updated is None:
            return False
        db.execute("INSERT INTO review_decisions (decision_id,evidence_id,offer_index,revision,actor,reason)"
                   " VALUES (%s,%s,%s,%s,%s,%s)", (uuid4(), evidence_id, offer_index, updated[0], actor, reason))
        return True


def decide_review(db, evidence_id, offer_index, expected_revision, actor, reason, state, *,
                  evidence, active_evidence, environment, offer=None):
    """Fence a review against raw edits/revocation and update its projection atomically."""
    if not evidence or not evidence.get("scope") or not evidence.get("subject_ref") or not evidence.get("message_id"):
        return False
    if state == "RESOLVED":
        if offer is None or not isinstance(offer.origin, str) or not isinstance(offer.destination, str):
            raise ValueError("Invalid review route")
        if (not offer.origin.strip() or not offer.destination.strip() or len(offer.origin) > 80
                or len(offer.destination) > 80 or offer.seats is not None
                and (type(offer.seats) is not int or not 0 <= offer.seats <= 12)):
            raise ValueError("Invalid review route")
        first, last = resolve_place(db, offer.origin), resolve_place(db, offer.destination)
        if first is None or last is None or first == last:
            raise ValueError("Invalid review route")
        policy = db.execute("SELECT min_minutes,max_minutes,buffer_minutes FROM route_policies "
                            "WHERE origin=%s AND destination=%s", (first, last)).fetchone()
        if not policy or validate_route_policy(*policy) != policy:
            raise ValueError("Route policy is required")
    with db.transaction():
        lock_subject(db, environment, evidence["scope"], evidence["subject_ref"])
        lock_message(db, environment, evidence["scope"], evidence["message_id"])
        lock_evidence(db, evidence_id)
        current = active_evidence()
        if (not current or current.get("id") != str(evidence_id)
                or current.get("scope") != evidence["scope"]
                or current.get("subject_ref") != evidence["subject_ref"]
                or current.get("authorization_revision") != evidence.get("authorization_revision")
                or current.get("edit_revision") != evidence.get("edit_revision")):
            return False
        if not record_review(db, evidence_id, offer_index, expected_revision, actor, reason, state):
            return False
        if state == "REJECTED":
            db.execute("DELETE FROM observations WHERE evidence_id=%s AND offer_index=%s",
                       (evidence_id, offer_index))
        else:
            if offer is None:
                raise ValueError("Verified route is required")
            projected = process_evidence(db, evidence_id, current, offers=[offer], first_index=offer_index)
            if not projected and not db.execute(
                "SELECT 1 FROM observations WHERE evidence_id=%s AND offer_index=%s",
                (evidence_id, offer_index),
            ).fetchone():
                raise ValueError("projection_failed")
        return True
