from uuid import uuid4

from psycopg.types.json import Jsonb

from .models import Notification


def enqueue_transition(conn, reservation, now, *, refund_required=None):
    payload = {"state": reservation["state"]}
    if refund_required is not None:
        payload["refund_required"] = refund_required
    conn.execute(
        """INSERT INTO notification_outbox
           (event_id, event_type, reservation_id, aggregate_version, occurred_at, payload)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (
            uuid4(), f"reservation.{reservation['state'].lower()}.v1",
            reservation["reservation_id"], reservation["version"], now, Jsonb(payload),
        ),
    )


def deliver(conn, send, max_attempts, reservation_id):
    """Deliver one durable event at least once using its stable id as the recipient's dedupe key."""
    row = conn.execute(
        """SELECT event_id, event_type, reservation_id, aggregate_version, occurred_at, payload, attempts
           FROM notification_outbox
           WHERE delivered_at IS NULL AND failed_at IS NULL AND next_attempt_at <= clock_timestamp()
             AND (%(reservation_id)s::uuid IS NULL OR reservation_id = %(reservation_id)s)
           ORDER BY next_attempt_at, event_id
           LIMIT 1 FOR UPDATE SKIP LOCKED""",
        {"reservation_id": reservation_id},
    ).fetchone()
    if row is None:
        return False
    attempt = row.pop("attempts") + 1
    message = Notification(**row)
    try:
        send(message)
    except Exception:
        delay_seconds = 2 ** min(attempt - 1, 8)
        conn.execute(
            """UPDATE notification_outbox SET attempts = %s,
                   next_attempt_at = clock_timestamp() + make_interval(secs => %s),
                   failed_at = CASE WHEN %s >= %s THEN clock_timestamp() END
               WHERE event_id = %s""",
            (attempt, delay_seconds, attempt, max_attempts, message.event_id),
        )
    else:
        conn.execute(
            """UPDATE notification_outbox SET attempts = %s, delivered_at = clock_timestamp()
               WHERE event_id = %s""", (attempt, message.event_id),
        )
    return True
