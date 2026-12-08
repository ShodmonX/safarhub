from base64 import b64decode
from datetime import datetime, timezone
from os import environ
from threading import Thread
from time import sleep
from uuid import UUID

import psycopg
from nacl.public import PrivateKey, SealedBox

from safarhub_contracts.broker import connect_broker
from safarhub_contracts.delivery import ConfirmedPublisher, publish_pending
from safarhub_contracts.internal_http import secret, serve, verify_token
from safarhub_telegram_listener.source import build_source_event

from .authorization import check, reconcile_expired
from .ingest import invalidate_observation, persist_observation
from .source_permissions import approved_chats, configured_ref, opaque, scope, source_proof
from .runtime_state import BROKER_READY


def now():
    return datetime.now(timezone.utc)


def connect():
    return psycopg.connect(host="postgres", dbname="safarhub", user="raw_app",
                           password=secret("raw_app"), connect_timeout=5)


def record_listener_heartbeat(db, source_id, received_at, event_count, matched_at):
    if type(event_count) is not int or event_count < 0:
        raise ValueError("Invalid listener event count")
    if matched_at is not None and matched_at.tzinfo is None:
        raise ValueError("Listener match time must include a timezone")
    db.execute("""
        INSERT INTO listener_heartbeats(source_id,received_at,event_count,matched_at)
        VALUES (%s,%s,%s,%s)
        ON CONFLICT (source_id) DO UPDATE SET received_at=excluded.received_at,
          event_count=listener_heartbeats.event_count+excluded.event_count,
          matched_at=CASE WHEN excluded.matched_at IS NULL THEN listener_heartbeats.matched_at
                          WHEN listener_heartbeats.matched_at IS NULL THEN excluded.matched_at
                          ELSE GREATEST(listener_heartbeats.matched_at,excluded.matched_at) END
    """, (source_id, received_at, event_count, matched_at))


def active_evidence(db, ids, environment):
    proof = source_proof()
    current_sources = [opaque("chat", chat) for chat in approved_chats()] if proof else []
    return db.execute("""
        SELECT m.id, m.encrypted_content, m.subject_ref, m.source_id, m.authored_at, m.received_at,
               m.message_id, m.edit_revision, m.authorization_revision,
               g.purposes,g.revision,
               CASE WHEN isfinite(g.effective_at) THEN g.effective_at::text ELSE NULL END AS grant_effective_at,
               CASE WHEN g.expires_at IS NULL OR isfinite(g.expires_at) THEN g.expires_at::text ELSE NULL END AS grant_expires_at,
               CASE WHEN g.revoked_at IS NULL OR isfinite(g.revoked_at) THEN g.revoked_at::text ELSE NULL END AS grant_revoked_at,
               COALESCE('AI_PROCESS'=ANY(g.purposes) AND m.authorization_revision=g.revision
                        AND g.ai_proof_ref=%s, FALSE) AS ai_allowed
        FROM message_versions m
        JOIN source_authorizations g USING (source_id,subject_ref)
        WHERE m.id=ANY(%s::uuid[]) AND m.revoked_at IS NULL AND m.encrypted_content IS NOT NULL
          AND m.permission_ref = g.proof_ref
          AND m.collection_epoch = g.collection_epoch
          AND g.environment=%s AND g.revoked_at IS NULL AND g.effective_at<=now()
          AND (g.expires_at IS NULL OR g.expires_at>now()) AND 'PUBLISH'=ANY(g.purposes)
          AND (g.proof_ref='synthetic-fixture' OR
               (g.proof_ref=%s AND m.source_id=ANY(%s::uuid[])))
          AND NOT EXISTS (
              SELECT 1 FROM message_versions newer
              WHERE newer.source_id=m.source_id AND newer.message_id=m.message_id
                AND newer.edit_revision>m.edit_revision
          )
    """, (configured_ref("TELEGRAM_AI_PERMISSION_REF"), ids, environment, proof, current_sources)).fetchall()


def observe(payload, environment):
    proof = source_proof()
    if not proof:
        return None
    try:
        source, subject = scope(payload["chat_id"], payload["user_id"])
    except PermissionError:
        return None
    message_id, edit_revision = payload["message_id"], payload["edit_revision"]
    if (type(message_id) is not int or message_id <= 0 or
            type(edit_revision) is not int or not 0 <= edit_revision < 2**63):
        raise ValueError("Invalid Telegram message identity")
    if not isinstance(payload["text"], str) or not payload["text"].strip():
        raise ValueError("Expected text or caption")
    authored = datetime.fromisoformat(payload["authored_at"])
    at = now()
    with connect() as db:
        decision = check(db, subject, source, str(message_id), "COLLECT", at, environment,
                         proof_ref=proof)
        if not decision.allowed:
            return None
        event = build_source_event(source, subject, str(message_id), payload["text"],
                                   authored, environment, decision.revision, received_at=at,
                                   edit_revision=edit_revision)
        return persist_observation(db, event, environment=environment, at=at)


def dispatch(path, payload, header):
    environment = environ["SAFARHUB_ENV"]
    if path == "/mtproto/heartbeat":
        verify_token(header, "telegram_ingest_token")
        chat_ids, counts = payload.get("chat_ids"), payload.get("event_counts")
        matched_times = payload.get("last_matched_at", {})
        if (not isinstance(chat_ids, list) or len(chat_ids) > 50 or not isinstance(counts, dict)
                or not isinstance(matched_times, dict)
                or any(type(chat_id) is not int or chat_id not in approved_chats() for chat_id in chat_ids)
                or any(type(value) is not int or value < 0 for value in counts.values())
                or any(str(chat_id) not in {str(value) for value in chat_ids}
                       for chat_id in matched_times)):
            raise ValueError("Invalid heartbeat")
        at = now()
        with connect() as db:
            for chat_id in chat_ids:
                source = opaque("chat", chat_id)
                count = counts.get(str(chat_id), counts.get(chat_id, 0))
                raw_matched = matched_times.get(str(chat_id), matched_times.get(chat_id))
                try:
                    matched = datetime.fromisoformat(raw_matched) if raw_matched is not None else None
                except (TypeError, ValueError):
                    raise ValueError("Invalid heartbeat match time") from None
                if matched is not None and matched.tzinfo is None:
                    raise ValueError("Invalid heartbeat match time")
                record_listener_heartbeat(db, source, at, count, matched)
        return {"status": "ok"}
    if path == "/mtproto/invalidate":
        verify_token(header, "telegram_ingest_token")
        if (type(payload.get("chat_id")) is not int or type(payload.get("user_id")) is not int
                or type(payload.get("message_id")) is not int or type(payload.get("edit_revision")) is not int):
            raise ValueError("Invalid message invalidation")
        source, subject = scope(payload["chat_id"], payload["user_id"])
        with connect() as db:
            invalidated = invalidate_observation(db, source, subject, str(payload["message_id"]),
                                                 payload["edit_revision"], environment=environment)
        return {"status": "invalidated" if invalidated else "ignored"}
    if path.startswith("/admin/"):
        from .admin_api import dispatch as admin_dispatch
        with connect() as db:
            return admin_dispatch(db, path, payload, header)
    if path == "/mtproto/message":
        verify_token(header, "telegram_ingest_token")
        reference = observe(payload, environment)
        return {"reference": str(reference) if reference else None}
    if path not in {"/allowed", "/evidence", "/metadata"}:
        raise ValueError("Unknown path")
    verify_token(header, "catalog_token")
    ids = payload["ids"]
    if not isinstance(ids, list) or len(ids) > 500:
        raise ValueError
    with connect() as db:
        rows = active_evidence(db, [UUID(value) for value in ids], environment)
    if path == "/allowed":
        return {"ids": [str(row[0]) for row in rows]}
    if path == "/metadata":
        return {"evidence": [
            {"id": str(row[0]), "subject_ref": str(row[2]), "source_id": str(row[3]),
             "authored_at": row[4].isoformat(), "received_at": row[5].isoformat(),
             "message_id": row[6], "edit_revision": row[7], "authorization_revision": row[8],
             "purposes": row[9], "grant_revision": row[10], "effective_at": row[11],
             "expires_at": row[12], "revoked_at": row[13]}
            for row in rows
        ]}
    if len(ids) != 1 or not rows:
        return {"evidence": None}
    (reference, ciphertext, subject, source, authored, received, message_id, edit_revision, revision,
     _purposes, _grant_revision, _effective_at, _expires_at, _revoked_at, ai_allowed) = rows[0]
    private = PrivateKey(b64decode(secret("raw_private_key"), validate=True))
    text = SealedBox(private).decrypt(b64decode(ciphertext, validate=True)).decode("utf-8")
    return {"evidence": {"id": str(reference), "text": text, "subject_ref": str(subject), "scope": str(source),
                         "message_id": message_id, "edit_revision": edit_revision,
                         "authorization_revision": revision,
                         "authored_at": authored.isoformat(), "received_at": received.isoformat(),
                         "timezone": environ.get("SAFARHUB_TIMEZONE", "Asia/Tashkent"),
                         "ai_allowed": ai_allowed}}


def drain():
    while True:
        try:
            environment = environ["SAFARHUB_ENV"]
            with connect_broker("raw", environment) as broker, connect() as db:
                publisher = ConfirmedPublisher(broker.channel(), environment=environment)
                BROKER_READY.set()
                while True:
                    broker.process_data_events(time_limit=0.1)
                    if not publish_pending(db, publisher, limit=20):
                        sleep(0.5)
        except Exception:
            BROKER_READY.clear()
            sleep(2)


def ready():
    if not BROKER_READY.is_set():
        return False
    with connect() as db:
        return db.execute("SELECT to_regclass('raw.message_versions')").fetchone()[0] is not None


if __name__ == "__main__":
    def sweep_expired():
        while True:
            try:
                with connect() as db:
                    reconcile_expired(db, at=now(), environment=environ["SAFARHUB_ENV"], limit=500)
            except Exception:
                pass
            sleep(30)

    Thread(target=drain, daemon=True).start()
    Thread(target=sweep_expired, daemon=True).start()
    serve(dispatch, port=8080, ready=ready)
