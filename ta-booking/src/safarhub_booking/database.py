from datetime import datetime

from .models import Authority, BookingError, Reservation
from .notifications import enqueue_transition


RESERVATION_FIELDS = """
    reservation_id, trip_id, request_id, count, state, version, created_at,
    expires_at, driver_accepted, passenger_accepted
"""
MAX_INTEGER = 2**31 - 1


def require_ref(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\0" in value:
        raise BookingError("invalid_reference", "Expected a nonempty opaque reference")


def require_quantity(value, *, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_INTEGER:
        raise BookingError("invalid_number", "Expected an integer quantity in range")


def require_instant(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise BookingError("invalid_time", "Expected a timezone-aware instant")


def require_route(origin, destination):
    require_ref(origin)
    require_ref(destination)
    if origin == destination:
        raise BookingError("invalid_route", "Endpoints must differ")


def require_row(row, code, message):
    if row is None:
        raise BookingError(code, message)
    return row


def db_now(conn):
    return conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]


def lock_passenger_account(conn, account_ref):
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"booking:passenger:{account_ref}",),
    )


def active_authority(conn, authority_ref, *, role=None):
    row = conn.execute(
        """SELECT authority_ref, subject_ref, role FROM authorities
           WHERE authority_ref = %s AND revoked_at IS NULL FOR SHARE""",
        (authority_ref,),
    ).fetchone()
    if row is None or (role is not None and row["role"] != role):
        raise BookingError("invalid_authority", "Current authority with the required role is needed")
    return Authority(**row)


def locked_trip(conn, trip_id):
    return require_row(
        conn.execute("SELECT * FROM trips WHERE trip_id = %s FOR NO KEY UPDATE", (trip_id,)).fetchone(),
        "unknown_trip", "Unknown trip",
    )


def reservation_row(conn, reservation_id):
    return require_row(
        conn.execute(
            f"SELECT {RESERVATION_FIELDS} FROM reservations WHERE reservation_id = %s",
            (reservation_id,),
        ).fetchone(),
        "unknown_reservation", "Unknown reservation",
    )


def reservation_with_trip_lock(conn, reservation_id):
    reservation = reservation_row(conn, reservation_id)
    trip = locked_trip(conn, reservation["trip_id"])
    return reservation_row(conn, reservation_id), trip


def participant_role(conn, authority, reservation, trip, *, allow_admin=False):
    if authority.role == "ADMIN" and allow_admin:
        return "ADMIN"
    if authority.role == "DRIVER" and authority.subject_ref == trip["driver_ref"]:
        return "DRIVER"
    if authority.role == "PASSENGER":
        request = conn.execute(
            "SELECT passenger_authority FROM requests WHERE request_id = %s",
            (reservation["request_id"],),
        ).fetchone()
        if request["passenger_authority"] == authority.authority_ref:
            return "PASSENGER"
    raise BookingError("not_participant", "A participant with authority over the reservation is needed")


def transition(conn, reservation_id, state, now, *, refund_required=None):
    reservation = conn.execute(
        f"""UPDATE reservations SET state = %s, version = version + 1
            WHERE reservation_id = %s RETURNING {RESERVATION_FIELDS}""",
        (state, reservation_id),
    ).fetchone()
    enqueue_transition(conn, reservation, now, refund_required=refund_required)
    return Reservation(**reservation)


def expire_trip_holds(conn, trip_id, now):
    expired = conn.execute(
        f"""UPDATE reservations SET state = 'EXPIRED', version = version + 1
            WHERE trip_id = %s AND state = 'HELD' AND expires_at <= %s
            RETURNING {RESERVATION_FIELDS}""",
        (trip_id, now),
    ).fetchall()
    for reservation in expired:
        enqueue_transition(conn, reservation, now)
    return len(expired)


def cancel_reservation(conn, reservation, now, role, reason, idempotency_key=None):
    conn.execute(
        """INSERT INTO cancellations
           (reservation_id, actor_role, reason, idempotency_key, cancelled_at)
           VALUES (%s, %s, %s, %s, %s)""",
        (reservation["reservation_id"], role, reason, idempotency_key, now),
    )
    return transition(conn, reservation["reservation_id"], "CANCELLED", now, refund_required=False)


def locked_request(conn, request_id):
    owner = require_row(
        conn.execute("SELECT passenger_authority FROM requests WHERE request_id = %s", (request_id,)).fetchone(),
        "unknown_request", "Unknown passenger request",
    )
    active_authority(conn, owner["passenger_authority"], role="PASSENGER")
    return conn.execute("SELECT * FROM requests WHERE request_id = %s FOR NO KEY UPDATE", (request_id,)).fetchone()


def allocated(conn, trip_id):
    return conn.execute(
        """SELECT COALESCE(SUM(count), 0) AS seats FROM reservations
           WHERE trip_id = %s AND state IN ('HELD', 'CONFIRMED', 'FULFILLED', 'NO_SHOW')""",
        (trip_id,),
    ).fetchone()["seats"]
