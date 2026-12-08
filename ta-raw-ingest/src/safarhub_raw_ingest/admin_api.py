from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from nacl.signing import VerifyKey
from psycopg.types.json import Jsonb

from safarhub_contracts.internal_admin import verify_context
from safarhub_contracts.internal_http import ServiceError
from safarhub_contracts.admin_fence import lock_subject

from .authorization import retire_expired_authorization, revoke, revoke_ai_permission
from .source_permissions import approved_chats, configured_ref, opaque, source_proof


def _error(code):
    return ServiceError({"scope": 403, "invalid": 400, "stale": 412, "conflict": 409}.get(code, 503), code)


def _context(path, payload, header):
    try:
        key_path = Path("/run/secrets/admin_public_key")
        public = base64.b64decode(key_path.read_text().strip(), validate=True)
        return verify_context(header, VerifyKey(public), environment=__import__("os").environ["SAFARHUB_ENV"],
                              audience="raw", route=path, payload=payload)
    except Exception:
        raise _error("scope") from None


def _actor_ref(actor):
    from hmac import digest
    from safarhub_contracts.internal_http import secret

    return uuid5(NAMESPACE_URL, digest(secret("telegram_identity").encode(),
                                       f"admin:{actor}".encode(), "sha256").hex())


def _allowed_source(source_id):
    return any(str(opaque("chat", chat_id)) == str(source_id) for chat_id in approved_chats())


def _has_scope(claims, role, source_id):
    return any(
        item.get("role") == role and item.get("environment") == claims["environment"]
        and (item.get("scope_type") == "global"
             or (item.get("scope_type") == "source" and item.get("scope_id") == str(source_id)))
        for item in claims["grants"]
    )


def _require(claims, role, source_id=None):
    if source_id is None:
        if not any(g.get("role") == role and g.get("environment") == claims["environment"]
                   for g in claims["grants"]):
            raise _error("scope")
    elif not _has_scope(claims, role, source_id):
        raise _error("scope")


def _authorization_snapshot(row):
    if row is None:
        return None
    return {"revision": row[0], "revoked_at": row[1].isoformat() if row[1] else None,
            "expires_at": row[2].isoformat() if row[2] else None, "purposes": row[3],
            "proof_ref": row[4], "ai_proof_ref": row[5],
            "collection_epoch": row[6].isoformat() if row[6] else None,
            "effective_at": row[7].isoformat() if row[7] else None}


def dispatch(db, path, payload, header):
    claims = _context(path, payload, header)
    db.execute("SET LOCAL lock_timeout='2s'")
    if path == "/admin/operations":
        action = payload.get("action")
        global_auditor = any(g.get("role") == "AUDITOR" and g.get("environment") == claims["environment"]
                             and g.get("scope_type") == "global" for g in claims["grants"])
        service_auditor = any(g.get("role") == "AUDITOR" and g.get("environment") == claims["environment"]
                              and g.get("scope_type") == "service" and g.get("scope_id") == "raw"
                              for g in claims["grants"])
        ops_service = any(g.get("role") == "OPS" and g.get("environment") == claims["environment"]
                          and (g.get("scope_type") == "global"
                               or (g.get("scope_type") == "service" and g.get("scope_id") == "raw"))
                          for g in claims["grants"])
        if action == "audit":
            if not (global_auditor or service_auditor):
                raise _error("scope")
            limit = payload.get("limit", 200)
            if type(limit) is not int or not 1 <= limit <= 200:
                raise _error("invalid")
            rows = db.execute("""SELECT actor_ref,target_ref,source_id,action,reason_code,
                    prior_revision,new_revision,import_id,occurred_at FROM admin_audit
                WHERE environment=%s ORDER BY occurred_at DESC,audit_id DESC LIMIT 500""",
                (claims["environment"],)).fetchall()
            actions = []
            for row in rows:
                if not (global_auditor or (service_auditor
                                           and _has_scope(claims, "AUDITOR", str(row[2])))):
                    continue
                actions.append({"actor_ref": str(row[0]), "target_ref": str(row[1]),
                                "source_id": str(row[2]), "action": row[3],
                                "reason_code": row[4], "prior_revision": row[5],
                                "new_revision": row[6], "request_ref": str(row[7]) if row[7] else None,
                                "occurred_at": row[8].isoformat()})
                if len(actions) == limit:
                    break
            return {"actions": actions}
        if not ops_service:
            raise _error("scope")
        pending_age = db.execute("""SELECT COALESCE(extract(epoch FROM now()-min(created_at))::bigint,0)
            FROM outbox_events WHERE published_at IS NULL""").fetchone()[0]
        dead_letters = db.execute("SELECT count(*) FROM dead_letter_events WHERE consumer='ta-raw-ingest'").fetchone()[0]
        backlog = consumers = dlq_backlog = None
        try:
            from safarhub_contracts.broker import connect_broker
            with connect_broker("raw", claims["environment"]) as broker:
                channel = broker.channel()
                source = channel.queue_declare(queue="ta.raw-ingest.source.q", passive=True).method
                dlq = channel.queue_declare(queue="ta.raw-ingest.source.q.dlq", passive=True).method
                backlog, consumers, dlq_backlog = source.message_count, source.consumer_count, dlq.message_count
        except Exception:
            pass
        from .runtime_state import BROKER_READY
        return {"metrics": {"service_healthy": BROKER_READY.is_set(),
                             "outbox_oldest_seconds": int(pending_age or 0),
                             "queue_backlog": backlog, "consumer_count": consumers,
                             "dead_letter_count": int(dead_letters or 0),
                             "dead_letter_queue_backlog": dlq_backlog}}
    if path == "/admin/sources":
        _require(claims, "SOURCE_ADMIN")
        sources = [opaque("chat", chat) for chat in approved_chats()]
        visible = [source for source in sources if _has_scope(claims, "SOURCE_ADMIN", source)]
        if not visible:
            return {"sources": []}
        selected = payload.get("source_id")
        if selected and (selected not in {str(source) for source in visible}):
            raise _error("scope")
        current_proof = source_proof()
        with db.cursor() as cursor:
            if selected:
                after = payload.get("after") or None
                try:
                    if after:
                        __import__("uuid").UUID(after)
                except ValueError:
                    raise _error("invalid") from None
                cursor.execute("""
                    SELECT g.source_id,g.subject_ref,g.revision,
                           CASE WHEN g.revoked_at IS NULL OR isfinite(g.revoked_at) THEN g.revoked_at::text END,
                           CASE WHEN g.expires_at IS NULL OR isfinite(g.expires_at) THEN g.expires_at::text END,
                           g.purposes,CASE WHEN isfinite(g.effective_at) THEN g.effective_at::text END,
                           h.received_at,h.matched_at,m.last_received,g.proof_ref,h.event_count,
                           CASE WHEN g.revoked_at IS NULL AND g.effective_at<=now()
                             AND (g.expires_at IS NULL OR g.expires_at>now()) AND g.proof_ref=%s
                             AND 'COLLECT'=ANY(g.purposes) AND 'PUBLISH'=ANY(g.purposes)
                             THEN 'Faol' ELSE 'Bekor qilingan yoki yaroqsiz' END AS grant_status,
                           m.evidence_versions
                    FROM source_authorizations g LEFT JOIN listener_heartbeats h USING(source_id)
                    LEFT JOIN LATERAL (SELECT max(x.received_at) AS last_received,
                          count(*) FILTER (WHERE x.revoked_at IS NULL AND x.encrypted_content IS NOT NULL) AS evidence_versions
                        FROM message_versions x JOIN source_authorizations current
                          ON current.source_id=x.source_id AND current.subject_ref=x.subject_ref
                            AND current.environment=g.environment
                        WHERE x.source_id=g.source_id AND x.subject_ref=g.subject_ref
                          AND x.collection_epoch=current.collection_epoch AND x.permission_ref=current.proof_ref) m ON true
                    WHERE g.environment=%s AND g.source_id=%s
                      AND (%s::uuid IS NULL OR g.subject_ref>%s::uuid)
                    ORDER BY g.subject_ref LIMIT 100
                """, (current_proof, claims["environment"], selected, after, after))
                members = cursor.fetchall()
                return {"sources": [
                    {"source_label": f"Telegram · {str(source)[:8]}",
                     "proof_reference": "Bor" if proof else "Sozlanmagan",
                     "heartbeat": heartbeat.isoformat() if heartbeat else "Ulanmagan",
                     "last_matched_update": matched.isoformat() if matched else "Mos xabar yo‘q",
                     "last_update": last_update.isoformat() if last_update else "Xabar kelmagan",
                     "ingest_status": "Faol" if heartbeat and heartbeat > datetime.now(timezone.utc) - timedelta(seconds=45)
                                        else "Uzilgan yoki noma’lum",
                     "event_count": str(event_count or 0),
                     "active_grants": grant_status, "purposes": ", ".join(purposes or []),
                     "effective_at": effective_at or "—",
                     "expires_at": expiry or "Cheklanmagan",
                     "erasure_status": "Manba dalili o‘chirilgan" if revoked else "—",
                     "downstream_withdrawal": "Tasdiq kuzatilmaydi" if revoked else "—",
                     "evidence_versions": str(evidence_versions or 0),
                     "source_id": str(source), "subject_ref": str(subject), "revision": revision}
                    for (source, subject, revision, revoked, expiry, purposes, effective_at,
                         heartbeat, matched, last_update,
                         proof, event_count, grant_status, evidence_versions) in members
                ], "next_cursor": str(members[-1][1]) if len(members) == 100 else None}
            cursor.execute("""
                SELECT scope.source_id,h.received_at,h.matched_at,m.last_received,h.event_count,
                       count(g.subject_ref) FILTER (WHERE g.revoked_at IS NULL
                         AND g.effective_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
                         AND g.proof_ref=%s AND 'COLLECT'=ANY(g.purposes) AND 'PUBLISH'=ANY(g.purposes)) AS active_count,
                       count(g.subject_ref) AS grant_count
                FROM unnest(%s::uuid[]) AS scope(source_id)
                LEFT JOIN listener_heartbeats h USING(source_id)
                LEFT JOIN source_authorizations g ON g.source_id=scope.source_id AND g.environment=%s
                LEFT JOIN LATERAL (SELECT max(x.received_at) AS last_received FROM message_versions x
                    JOIN source_authorizations current ON current.source_id=x.source_id
                      AND current.subject_ref=x.subject_ref AND current.environment=%s
                    WHERE x.source_id=scope.source_id AND x.collection_epoch=current.collection_epoch
                      AND x.permission_ref=current.proof_ref AND x.revoked_at IS NULL
                      AND x.encrypted_content IS NOT NULL) m ON true
                GROUP BY scope.source_id,h.received_at,h.matched_at,m.last_received,h.event_count ORDER BY scope.source_id
            """, (current_proof, visible, claims["environment"], claims["environment"]))
            rows = cursor.fetchall()
        proof_available = bool(source_proof())
        return {"sources": [
            {"source_label": f"Telegram · {str(source)[:8]}",
             "proof_reference": "Bor" if proof_available else "Sozlanmagan",
             "heartbeat": heartbeat.isoformat() if heartbeat else "Ulanmagan",
             "last_matched_update": matched.isoformat() if matched else "Mos xabar yo‘q",
             "last_update": last_update.isoformat() if last_update else "Xabar kelmagan",
             "ingest_status": "Faol" if heartbeat and heartbeat > datetime.now(timezone.utc) - timedelta(seconds=45)
                                else "Uzilgan yoki noma’lum",
             "active_grants": str(active_count or 0), "event_count": str(event_count or 0),
             "evidence_versions": "—",
             "source_id": str(source), "subject_ref": "", "revision": ""}
            for source, heartbeat, matched, last_update, event_count, active_count, _grant_count in rows
        ]}
    if path == "/admin/import/preview":
        source_id = payload.get("source_id", "")
        _require(claims, "SOURCE_ADMIN", source_id)
        if not _allowed_source(source_id):
            raise _error("scope")
        proof = source_proof()
        if not proof:
            raise _error("unavailable")
        if configured_ref("TELEGRAM_SOURCE_PERMISSION_REF") is None:
            raise _error("unavailable")
        reason = payload.get("reason", "")
        if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500:
            raise _error("invalid")
        try:
            raw_records = payload["records"]
            records = json.loads(raw_records) if isinstance(raw_records, str) else raw_records
            if not isinstance(records, list) or not records or len(records) > 1000:
                raise ValueError
            normalized = []
            users = set()
            for record in records:
                if not isinstance(record, dict) or set(record) != {"user_id", "ai"}:
                    raise ValueError
                user_id, ai = record["user_id"], record["ai"]
                if type(user_id) is not int or user_id <= 0 or type(ai) is not bool or user_id in users:
                    raise ValueError
                users.add(user_id)
                normalized.append({"subject_ref": str(opaque("subject", user_id)), "ai": ai})
        except (KeyError, TypeError, ValueError):
            raise _error("invalid") from None
        source = str(source_id)
        purpose = ["COLLECT", "PUBLISH"]
        digest = hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with db.transaction():
            existing = db.execute("""
                SELECT subject_ref,revision,revoked_at,expires_at,purposes,proof_ref,ai_proof_ref,
                       collection_epoch,effective_at
                FROM source_authorizations WHERE environment=%s AND source_id=%s
                  AND subject_ref=ANY(%s::uuid[])
            """, (claims["environment"], source, [row["subject_ref"] for row in normalized])).fetchall()
            by_subject = {str(row[0]): row for row in existing}
            counts = {"added": 0, "updated": 0, "unchanged": 0}
            entries = []
            for item in normalized:
                row = by_subject.get(item["subject_ref"])
                ai_proof = configured_ref("TELEGRAM_AI_PERMISSION_REF") if item["ai"] else None
                if item["ai"] and not ai_proof:
                    raise _error("invalid")
                purposes = ["COLLECT", "PUBLISH"] + (["AI_PROCESS"] if item["ai"] else [])
                current = bool(row and row[2] is None and (row[3] is None or row[3] > datetime.now(timezone.utc))
                               and row[8] <= datetime.now(timezone.utc)
                               and row[4] == purposes and row[5] == proof and row[6] == ai_proof)
                kind = "unchanged" if current else "updated" if row and row[2] is None else "added"
                counts[kind] += 1
                entries.append({"subject_ref": item["subject_ref"], "ai": item["ai"],
                                "expected_revision": row[1] if row else 0,
                                "expected_snapshot": _authorization_snapshot(row[1:] if row else None),
                                "ai_proof_ref": ai_proof, "action": kind})
            preview_id = uuid4()
            key = payload.get("idempotency_key", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key):
                raise _error("invalid")
            actor_ref = _actor_ref(claims["principal"])
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"raw-import-preview:{claims['environment']}:{actor_ref}:{key}",))
            prior = db.execute("""
                SELECT preview_id,source_id,payload_hash,entries,reason,expires_at,source_proof_ref
                FROM admin_import_previews WHERE environment=%s AND actor_ref=%s AND idempotency_key=%s
            """, (claims["environment"], actor_ref, key)).fetchone()
            if prior:
                if (str(prior[1]) != source or prior[2] != digest or prior[4] != reason.strip()
                        or prior[6] != proof):
                    raise _error("conflict")
                if prior[5] <= datetime.now(timezone.utc):
                    raise _error("stale")
                prior_counts = {name: sum(1 for entry in prior[3] if entry["action"] == name)
                                for name in ("added", "updated", "unchanged")}
                return {"preview_id": str(prior[0]), "payload_hash": prior[2], "counts": prior_counts,
                        "expires_in_seconds": max(0, int((prior[5] - datetime.now(timezone.utc)).total_seconds()))}
            db.execute("""
                INSERT INTO admin_import_previews(preview_id,environment,actor_ref,source_id,payload_hash,
                  entries,idempotency_key,reason,expires_at,source_proof_ref)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,now()+interval '5 minutes',%s)
            """, (preview_id, claims["environment"], actor_ref, source, digest,
                  Jsonb(entries), key, reason.strip(), proof))
            return {"preview_id": str(preview_id), "payload_hash": digest, "counts": counts,
                    "expires_in_seconds": 300}
    if path == "/admin/import/apply":
        source_id = payload.get("source_id", "")
        _require(claims, "SOURCE_ADMIN", source_id)
        preview_id, payload_hash = payload.get("preview_id", ""), payload.get("payload_hash", "")
        key = payload.get("idempotency_key", "")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key)
                or payload.get("if_match") != f'"{payload_hash}"'):
            raise _error("invalid")
        if not _allowed_source(source_id):
            raise _error("scope")
        current_proof = source_proof()
        if not current_proof or configured_ref("TELEGRAM_SOURCE_PERMISSION_REF") is None:
            raise _error("unavailable")
        actor = _actor_ref(claims["principal"])
        request_digest = hashlib.sha256(json.dumps(
            {"source_id": source_id, "preview_id": preview_id,
             "payload_hash": payload_hash, "if_match": payload["if_match"]},
            sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"raw-import-apply:{claims['environment']}:{actor}:{key}",))
            replay = db.execute("""
                SELECT request_digest,preview_id,response FROM admin_import_applies
                WHERE environment=%s AND actor_ref=%s AND idempotency_key=%s
            """, (claims["environment"], actor, key)).fetchone()
            if replay:
                if replay[0] != request_digest:
                    raise _error("conflict")
                preview_proof = db.execute("SELECT source_id,source_proof_ref FROM admin_import_previews "
                                           "WHERE preview_id=%s", (replay[1],)).fetchone()
                if not preview_proof or str(preview_proof[0]) != source_id or preview_proof[1] != current_proof:
                    raise _error("stale")
                return replay[2]
            row = db.execute("""
                SELECT source_id,payload_hash,entries,expires_at,consumed_at,import_id,reason,source_proof_ref
                FROM admin_import_previews WHERE preview_id=%s AND environment=%s AND actor_ref=%s
                FOR UPDATE
            """, (preview_id, claims["environment"], actor)).fetchone()
            if (not row or str(row[0]) != source_id or row[1] != payload_hash
                    or row[3] <= datetime.now(timezone.utc) or row[7] != current_proof):
                raise _error("stale")
            if row[4]:
                raise _error("conflict")
            import_id = uuid4()
            entries = sorted(row[2], key=lambda entry: entry["subject_ref"])
            for entry in entries:
                lock_subject(db, claims["environment"], source_id, entry["subject_ref"])
            live_preview = db.execute("SELECT expires_at,consumed_at FROM admin_import_previews "
                                      "WHERE preview_id=%s FOR UPDATE", (preview_id,)).fetchone()
            if not live_preview or live_preview[0] <= datetime.now(timezone.utc):
                raise _error("stale")
            if live_preview[1] is not None:
                raise _error("conflict")
            current_rows = {}
            for entry in entries:
                current = db.execute("""
                    SELECT revision,revoked_at,expires_at,purposes,proof_ref,ai_proof_ref,
                           collection_epoch,effective_at
                         ,collection_epoch
                    FROM source_authorizations
                    WHERE source_id=%s AND subject_ref=%s AND environment=%s FOR UPDATE
                """, (source_id, entry["subject_ref"], claims["environment"])).fetchone()
                current_rows[entry["subject_ref"]] = current
                if _authorization_snapshot(current) != entry["expected_snapshot"]:
                    raise _error("stale")
                if entry["ai"] and (not configured_ref("TELEGRAM_AI_PERMISSION_REF")
                                     or configured_ref("TELEGRAM_AI_PERMISSION_REF") != entry["ai_proof_ref"]):
                    raise _error("stale")
            for entry in entries:
                current = current_rows[entry["subject_ref"]]
                actual = current[0] if current else 0
                if actual != entry["expected_revision"]:
                    raise _error("stale")
                if entry["action"] == "unchanged":
                    if (not current or current[1] is not None or current[2] is not None
                            and current[2] <= datetime.now(timezone.utc)
                            or current[7] > datetime.now(timezone.utc)):
                        raise _error("stale")
                    continue
                prior_revision = actual
                if (current and current[1] is None and current[2] is not None
                        and current[2] <= datetime.now(timezone.utc)):
                    retired_revision = retire_expired_authorization(
                        db, source_id, entry["subject_ref"], expected_revision=actual,
                        at=datetime.now(timezone.utc), environment=claims["environment"],
                    )
                    if retired_revision is None:
                        raise _error("stale")
                    actual = retired_revision
                ai_proof = entry["ai_proof_ref"]
                purposes = ["COLLECT", "PUBLISH"] + (["AI_PROCESS"] if entry["ai"] else [])
                revision = actual + 1
                db.execute("""
                    INSERT INTO source_authorizations(source_id,subject_ref,environment,revision,effective_at,collection_epoch,
                      purposes,proof_ref,ai_proof_ref,revoked_at,expires_at)
                    VALUES (%s,%s,%s,%s,now(),now(),%s,%s,%s,NULL,NULL)
                    ON CONFLICT (source_id,subject_ref,environment) DO UPDATE SET revision=excluded.revision,
                      collection_epoch=CASE WHEN source_authorizations.revoked_at IS NULL
                        AND (source_authorizations.expires_at IS NULL OR source_authorizations.expires_at>now())
                        AND source_authorizations.proof_ref=excluded.proof_ref
                        AND 'PUBLISH'=ANY(source_authorizations.purposes)
                        THEN source_authorizations.collection_epoch ELSE excluded.collection_epoch END,
                      effective_at=excluded.effective_at,
                      purposes=excluded.purposes,proof_ref=excluded.proof_ref,
                      ai_proof_ref=excluded.ai_proof_ref,revoked_at=NULL,expires_at=NULL
                """, (source_id, entry["subject_ref"], claims["environment"], revision,
                      purposes, current_proof, ai_proof))
                db.execute("""
                    INSERT INTO admin_audit(audit_id,environment,actor_ref,target_ref,source_id,action,
                      reason_code,reason,prior_revision,new_revision,import_id,idempotency_key,request_digest)
                    VALUES (%s,%s,%s,%s,%s,'consent_import','consent_import',%s,%s,%s,%s,%s,%s)
                """, (uuid4(), claims["environment"], actor, entry["subject_ref"], source_id,
                      row[6], prior_revision or None, revision, import_id, f"{preview_id}:{entry['subject_ref']}",
                      payload_hash))
            response = {"import_id": str(import_id), "status": "applied"}
            db.execute("UPDATE admin_import_previews SET consumed_at=now(),import_id=%s WHERE preview_id=%s",
                       (import_id, preview_id))
            db.execute("""
                INSERT INTO admin_import_applies(environment,actor_ref,idempotency_key,request_digest,
                  preview_id,import_id,response) VALUES (%s,%s,%s,%s,%s,%s,%s)
            """, (claims["environment"], actor, key, request_digest, preview_id, import_id, Jsonb(response)))
            return response
    if path == "/admin/revoke":
        source_id, subject_ref = payload.get("source_id", ""), payload.get("subject_ref", "")
        _require(claims, "SOURCE_ADMIN", source_id)
        purpose = payload.get("purpose")
        if purpose not in {"AI_PROCESS", "all"}:
            raise _error("invalid")
        if not _allowed_source(source_id):
            raise _error("scope")
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", payload.get("reason_code", "")):
            raise _error("invalid")
        reason = payload.get("reason", "")
        key = payload.get("idempotency_key", "")
        if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500 or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key):
            raise _error("invalid")
        try:
            expected = int(payload["if_match"].strip('"'))
        except (KeyError, ValueError, AttributeError):
            raise _error("invalid") from None
        with db.transaction():
            request_digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            actor_ref = _actor_ref(claims["principal"])
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (f"raw-revoke:{claims['environment']}:{actor_ref}:{key}",))
            lock_subject(db, claims["environment"], source_id, subject_ref)
            replay = db.execute("SELECT request_digest,new_revision FROM admin_audit WHERE environment=%s "
                                "AND actor_ref=%s AND idempotency_key=%s ORDER BY occurred_at DESC LIMIT 1",
                                (claims["environment"], actor_ref, key)).fetchone()
            if replay:
                if replay[0] != request_digest:
                    raise _error("conflict")
                return {"status": "revoked", "revision": replay[1], "replayed": True}
            row = db.execute("SELECT revision,revoked_at,expires_at,purposes FROM source_authorizations WHERE source_id=%s "
                             "AND subject_ref=%s AND environment=%s FOR UPDATE",
                             (source_id, subject_ref, claims["environment"])).fetchone()
            if not row:
                raise _error("scope")
            if row[0] != expected:
                raise _error("stale")
            if purpose == "AI_PROCESS":
                if "AI_PROCESS" not in row[3]:
                    raise _error("stale")
                revoke_ai_permission(db, source_id, subject_ref, at=datetime.now(timezone.utc),
                                     environment=claims["environment"])
                action = "ai_consent_revoke"
            else:
                revoke(db, source_id, subject_ref, at=datetime.now(timezone.utc),
                       environment=claims["environment"])
                action = "source_consent_revoke"
            new_revision = db.execute("SELECT revision FROM source_authorizations WHERE source_id=%s "
                                      "AND subject_ref=%s AND environment=%s",
                                      (source_id, subject_ref, claims["environment"])).fetchone()[0]
            db.execute("""
                INSERT INTO admin_audit(audit_id,environment,actor_ref,target_ref,source_id,action,
                  reason_code,reason,prior_revision,new_revision,idempotency_key,request_digest)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (uuid4(), claims["environment"], _actor_ref(claims["principal"]), subject_ref,
                  source_id, action, payload["reason_code"], reason.strip(), row[0], new_revision, key,
                  request_digest))
            return {"status": "revoked", "revision": new_revision}
    raise _error("invalid")
