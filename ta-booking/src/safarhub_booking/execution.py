from uuid import uuid4

from .models import BookingError, ExecutionReceipt, SupportDispute
from .database import (
    active_authority,
    cancel_reservation,
    db_now,
    locked_trip,
    participant_role,
    require_quantity,
    require_ref,
    reservation_row,
    reservation_with_trip_lock,
    transition,
)


OUTCOMES = ("FULFILLED", "NO_SHOW", "CANCELLED")
DISPUTE_REASONS = ("OUTCOME", "CANCELLATION", "NO_SHOW", "OTHER")
RECEIPT_FIELDS = "receipt_id, trip_id, reservation_id, outcome, version, recorded_at"


def require_outcome(outcome):
    if outcome not in OUTCOMES:
        raise BookingError("invalid_outcome", "Unsupported execution outcome")


def verify_evidence(conn, trip_id, reservation_id, outcome, actor_ref, evidence_ref):
    require_outcome(outcome)
    require_ref(evidence_ref)
    authority = active_authority(conn, actor_ref)
    trip = locked_trip(conn, trip_id)
    reservation = reservation_row(conn, reservation_id)
    if reservation["trip_id"] != trip["trip_id"]:
        raise BookingError("evidence_conflict", "The reservation belongs to a different trip")
    role = participant_role(conn, authority, reservation, trip, allow_admin=True)
    if reservation["state"] != "CONFIRMED" or db_now(conn) < trip["departure_at"]:
        raise BookingError("unverifiable_execution", "Execution needs a confirmed reservation after departure")
    field = {
        "DRIVER": "driver_attested", "PASSENGER": "passenger_attested", "ADMIN": "admin_verified",
    }[role]
    evidence = conn.execute(
        f"""INSERT INTO execution_evidence
            (evidence_id, evidence_ref, trip_id, reservation_id, outcome, {field})
            VALUES (%s, %s, %s, %s, %s, true)
            ON CONFLICT (evidence_ref) DO UPDATE SET {field} = true
            WHERE execution_evidence.reservation_id = EXCLUDED.reservation_id
              AND execution_evidence.outcome = EXCLUDED.outcome
            RETURNING admin_verified OR (driver_attested AND passenger_attested) AS verified""",
        (uuid4(), evidence_ref, trip_id, reservation_id, outcome),
    ).fetchone()
    if evidence is None:
        raise BookingError("evidence_conflict", "The evidence reference has a different reservation or outcome")
    return evidence["verified"]


def record(conn, trip_id, outcome, actor_ref, evidence_ref, expected_version):
    require_outcome(outcome)
    require_ref(evidence_ref)
    require_quantity(expected_version)
    authority = active_authority(conn, actor_ref)
    trip = locked_trip(conn, trip_id)
    evidence = conn.execute(
        """SELECT evidence_id, reservation_id, outcome,
                  admin_verified OR (driver_attested AND passenger_attested) AS verified
           FROM execution_evidence
           WHERE trip_id = %s AND evidence_ref = %s""", (trip_id, evidence_ref),
    ).fetchone()
    if evidence is None or not evidence["verified"] or evidence["outcome"] != outcome:
        raise BookingError("unverified_evidence", "Verified execution evidence for this outcome is required")
    reservation = reservation_row(conn, evidence["reservation_id"])
    role = participant_role(conn, authority, reservation, trip, allow_admin=True)
    existing = conn.execute(
        f"SELECT {RECEIPT_FIELDS} FROM execution_receipts WHERE evidence_id = %s", (evidence["evidence_id"],),
    ).fetchone()
    if existing and existing["version"] == expected_version + 1:
        return ExecutionReceipt(**existing)
    if expected_version != trip["execution_version"]:
        raise BookingError("stale_version", "Expected execution version does not match")
    now = db_now(conn)
    if reservation["state"] != "CONFIRMED" or now < trip["departure_at"]:
        raise BookingError("reservation_closed", "Execution needs a confirmed reservation after departure")
    if outcome == "CANCELLED":
        cancel_reservation(conn, reservation, now, role, "EXECUTION")
    else:
        transition(conn, reservation["reservation_id"], outcome, now)
    row = conn.execute(
        f"""INSERT INTO execution_receipts (
                receipt_id, trip_id, reservation_id, evidence_id, outcome, version, recorded_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING {RECEIPT_FIELDS}""",
        (uuid4(), trip_id, reservation["reservation_id"], evidence["evidence_id"], outcome, expected_version + 1, now),
    ).fetchone()
    conn.execute("UPDATE trips SET execution_version = %s WHERE trip_id = %s", (row["version"], trip_id))
    return ExecutionReceipt(**row)


def open_dispute(conn, reservation_id, authority_ref, reason, idempotency_key):
    require_ref(idempotency_key)
    if reason not in DISPUTE_REASONS:
        raise BookingError("invalid_dispute", "Unsupported dispute reason")
    authority = active_authority(conn, authority_ref)
    reservation, trip = reservation_with_trip_lock(conn, reservation_id)
    role = participant_role(conn, authority, reservation, trip, allow_admin=True)
    if reservation["state"] not in ("CONFIRMED", "CANCELLED", "FULFILLED", "NO_SHOW"):
        raise BookingError("invalid_dispute", "This reservation has no confirmed booking or recorded outcome")
    result = conn.execute(
        """INSERT INTO disputes (dispute_id, reservation_id, idempotency_key, actor_role, reason, opened_at)
           VALUES (%s, %s, %s, %s, %s, clock_timestamp())
           ON CONFLICT (reservation_id, actor_role, idempotency_key) DO UPDATE SET reason = EXCLUDED.reason
           WHERE disputes.reason = EXCLUDED.reason
           RETURNING dispute_id, reservation_id, reason, opened_at""",
        (uuid4(), reservation_id, idempotency_key, role, reason),
    ).fetchone()
    if result is None:
        raise BookingError("idempotency_conflict", "This dispute key has a different reason")
    return SupportDispute(**result)
