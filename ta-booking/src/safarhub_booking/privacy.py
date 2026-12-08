from .models import BookingError
from .database import (
    RESERVATION_FIELDS,
    cancel_reservation,
    db_now,
    expire_trip_holds,
    lock_passenger_account,
    locked_trip,
)


def erase(conn, passenger_authority):
    """Remove passenger-owned references and release live allocations in one transaction."""
    authority = conn.execute(
        "SELECT authority_ref, role, account_ref, erased_at FROM authorities WHERE authority_ref = %s",
        (passenger_authority,),
    ).fetchone()
    if authority is None or authority["role"] != "PASSENGER":
        raise BookingError("invalid_authority", "A passenger authority is required for erasure")
    if authority["erased_at"]:
        return 0
    lock_passenger_account(conn, authority["account_ref"])
    authorities = conn.execute(
        """SELECT authority_ref FROM authorities WHERE role = 'PASSENGER' AND account_ref = %s
           ORDER BY authority_ref FOR UPDATE""", (authority["account_ref"],),
    ).fetchall()
    authority_ids = [row["authority_ref"] for row in authorities]
    if authority["authority_ref"] not in authority_ids:
        return 0
    requests = conn.execute(
        """SELECT request_id FROM requests WHERE passenger_authority = ANY(%s)
           ORDER BY request_id FOR UPDATE""", (authority_ids,),
    ).fetchall()
    request_ids = [request["request_id"] for request in requests]
    trips = conn.execute(
        """SELECT DISTINCT trip_id FROM reservations WHERE request_id = ANY(%s)
           ORDER BY trip_id""", (request_ids,),
    ).fetchall()
    for trip in trips:
        locked_trip(conn, trip["trip_id"])
    now = db_now(conn)
    rows = conn.execute(
        f"SELECT {RESERVATION_FIELDS} FROM reservations WHERE request_id = ANY(%s)", (request_ids,),
    ).fetchall()
    reservation_ids = [row["reservation_id"] for row in rows]
    conn.execute(
        """UPDATE notification_outbox SET failed_at = %s
           WHERE reservation_id = ANY(%s) AND delivered_at IS NULL AND failed_at IS NULL""",
        (now, reservation_ids),
    )
    for trip in trips:
        expire_trip_holds(conn, trip["trip_id"], now)
    for row in rows:
        if row["state"] == "CONFIRMED" or (row["state"] == "HELD" and row["expires_at"] > now):
            cancel_reservation(conn, row, now, "PASSENGER", "ERASURE")
    conn.execute(
        "UPDATE execution_evidence SET evidence_ref = NULL WHERE reservation_id = ANY(%s)", (reservation_ids,),
    )
    for table in ("reservations", "cancellations", "disputes"):
        conn.execute(f"UPDATE {table} SET idempotency_key = NULL WHERE reservation_id = ANY(%s)", (reservation_ids,))
    conn.execute("DELETE FROM proposals WHERE request_id = ANY(%s)", (request_ids,))
    conn.execute(
        """UPDATE requests SET passenger_authority = NULL, idempotency_key = NULL, origin = NULL,
               destination = NULL, window_from = NULL, window_to = NULL, erased_at = %s
           WHERE request_id = ANY(%s)""", (now, request_ids),
    )
    conn.execute(
        """UPDATE authorities SET account_ref = NULL, consent_ref = NULL, erased_at = %s,
               revoked_at = COALESCE(revoked_at, %s)
           WHERE authority_ref = ANY(%s)""", (now, now, authority_ids),
    )
    return len(requests)
