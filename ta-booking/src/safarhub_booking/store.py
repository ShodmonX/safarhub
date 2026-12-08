from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from safarhub_contracts.audit_refs import opaque_actor_ref

from .database import (
    RESERVATION_FIELDS,
    active_authority,
    allocated,
    cancel_reservation,
    db_now,
    expire_trip_holds,
    lock_passenger_account,
    locked_request,
    locked_trip,
    participant_role,
    require_instant,
    require_quantity,
    require_ref,
    require_route,
    require_row,
    reservation_row,
    reservation_with_trip_lock,
    transition,
)
from .execution import open_dispute, record, verify_evidence
from .models import (
    Authority,
    BookingError,
    ExecutionReceipt,
    InventorySnapshot,
    MatchProposal,
    PassengerRequest,
    Reservation,
    SupportDispute,
    TripOffer,
)
from .notifications import deliver, enqueue_transition
from .privacy import erase


REQUEST_VIEW = """
    SELECT request.request_id, request.passenger_authority, request.origin, request.destination,
           request.window_from, request.window_to, request.count,
           CASE
               WHEN request.erased_at IS NOT NULL THEN 'ERASED'
               WHEN last_reservation.state IS NOT NULL THEN last_reservation.state
               WHEN EXISTS (SELECT 1 FROM proposals WHERE request_id = request.request_id)
                   THEN 'PROPOSED'
               ELSE 'REQUESTED'
           END AS state
    FROM requests AS request
    LEFT JOIN LATERAL (
        SELECT state FROM reservations WHERE request_id = request.request_id
        ORDER BY created_at DESC, reservation_id DESC LIMIT 1
    ) AS last_reservation ON true
    WHERE request.request_id = %s
"""


class BookingStore:
    """Booking service command boundary for authenticated internal callers."""

    def __init__(self, dsn):
        self.dsn = dsn

    @staticmethod
    def migrate(dsn, *, app_role=None):
        config = Config()
        config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
        engine = create_engine(
            "postgresql+psycopg://", connect_args=conninfo_to_dict(dsn), poolclass=NullPool,
        )
        try:
            with engine.begin() as connection:
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                if app_role is not None:
                    session = connection.connection.driver_connection
                    role = sql.Identifier(app_role)
                    session.execute(sql.SQL("GRANT USAGE ON SCHEMA booking TO {}").format(role))
                    session.execute(sql.SQL(
                        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA booking TO {}",
                    ).format(role))
                    session.execute(sql.SQL(
                        "REVOKE ALL ON booking.admin_action_audit FROM {}",
                    ).format(role))
                    session.execute(sql.SQL(
                        "GRANT SELECT, INSERT ON booking.admin_action_audit TO {}",
                    ).format(role))
                    session.execute(sql.SQL(
                        "GRANT EXECUTE ON FUNCTION booking.prune_admin_action_audit(integer,integer) TO {}",
                    ).format(role))
                    session.execute(sql.SQL("REVOKE ALL ON booking.alembic_version FROM {}").format(role))
        finally:
            engine.dispose()

    @contextmanager
    def transaction(self):
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            conn.execute("SET LOCAL search_path TO pg_catalog, booking")
            yield conn

    def approve_driver_challenge(self, challenge_id, driver_ref, account_ref, review_ref, expires_at):
        for ref in (driver_ref, account_ref, review_ref):
            require_ref(ref)
        require_instant(expires_at)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO driver_subjects (subject_ref) VALUES (%s) ON CONFLICT DO NOTHING",
                (driver_ref,),
            )
            conn.execute(
                "SELECT subject_ref FROM driver_subjects WHERE subject_ref = %s FOR UPDATE",
                (driver_ref,),
            )
            existing = conn.execute(
                """SELECT subject_ref, account_ref, review_ref, expires_at
                   FROM driver_challenges WHERE challenge_id = %s""", (challenge_id,),
            ).fetchone()
            expected = dict(
                subject_ref=driver_ref, account_ref=account_ref, review_ref=review_ref,
                expires_at=expires_at,
            )
            if existing is not None:
                if existing == expected:
                    return
                raise BookingError("challenge_conflict", "The challenge already has different proof")
            revision = conn.execute(
                """UPDATE driver_subjects SET challenge_revision = challenge_revision + 1
                   WHERE subject_ref = %s RETURNING challenge_revision""", (driver_ref,),
            ).fetchone()["challenge_revision"]
            created = conn.execute(
                """INSERT INTO driver_challenges
                   (challenge_id, subject_ref, account_ref, review_ref, expires_at, revision)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING RETURNING challenge_id""",
                (challenge_id, driver_ref, account_ref, review_ref, expires_at, revision),
            ).fetchone()
            if created is None:
                raise BookingError("challenge_conflict", "The challenge or review is already registered")

    def verify_driver(self, challenge_id, account_ref, review_ref) -> Authority:
        require_ref(account_ref)
        require_ref(review_ref)
        with self.transaction() as conn:
            challenge = require_row(
                conn.execute(
                    "SELECT * FROM driver_challenges WHERE challenge_id = %s", (challenge_id,),
                ).fetchone(),
                "invalid_challenge", "No reviewed challenge matches",
            )
            subject = conn.execute(
                "SELECT * FROM driver_subjects WHERE subject_ref = %s FOR UPDATE",
                (challenge["subject_ref"],),
            ).fetchone()
            challenge = conn.execute(
                "SELECT * FROM driver_challenges WHERE challenge_id = %s", (challenge_id,),
            ).fetchone()
            if challenge["account_ref"] != account_ref or challenge["review_ref"] != review_ref:
                raise BookingError("invalid_challenge", "The challenge does not match the reviewed account")
            if challenge.get("review_state", "LEGACY_APPROVED") not in {"LEGACY_APPROVED", "APPROVED"}:
                raise BookingError("invalid_challenge", "The staged proof has not been approved")
            if challenge["authority_ref"] is not None:
                return active_authority(conn, challenge["authority_ref"], role="DRIVER")
            now = db_now(conn)
            if now >= challenge["expires_at"] or challenge["revision"] != subject["challenge_revision"]:
                raise BookingError("invalid_challenge", "The challenge is expired or superseded")
            account_conflict = conn.execute(
                """SELECT 1 FROM authorities WHERE role = 'DRIVER' AND account_ref = %s
                   AND subject_ref <> %s AND revoked_at IS NULL""",
                (account_ref, subject["subject_ref"]),
            ).fetchone()
            if account_conflict:
                raise BookingError("account_conflict", "The account has another current driver authority")
            conn.execute(
                """UPDATE authorities SET revoked_at = %s
                   WHERE role = 'DRIVER' AND subject_ref = %s AND revoked_at IS NULL""",
                (now, subject["subject_ref"]),
            )
            issued = conn.execute(
                """INSERT INTO authorities (authority_ref, subject_ref, role, account_ref, consent_ref)
                   VALUES (%s, %s, 'DRIVER', %s, %s)
                   ON CONFLICT DO NOTHING RETURNING authority_ref, subject_ref, role""",
                (uuid4(), subject["subject_ref"], account_ref, review_ref),
            ).fetchone()
            if issued is None:
                raise BookingError("account_conflict", "The account has another current driver authority")
            conn.execute(
                "UPDATE driver_challenges SET authority_ref = %s WHERE challenge_id = %s",
                (issued["authority_ref"], challenge_id),
            )
            return Authority(**issued)

    def grant_passenger(self, account_ref, consent_ref) -> Authority:
        require_ref(consent_ref)
        return self._grant_account(account_ref, "PASSENGER", consent_ref)

    def grant_admin(self, account_ref) -> Authority:
        return self._grant_account(account_ref, "ADMIN", None)

    def _grant_account(self, account_ref, role, consent_ref):
        require_ref(account_ref)
        fingerprint = sha256(consent_ref.encode()).digest() if consent_ref is not None else None
        with self.transaction() as conn:
            if role == "PASSENGER":
                lock_passenger_account(conn, account_ref)
            row = conn.execute(
                """INSERT INTO authorities
                   (authority_ref, subject_ref, role, account_ref, consent_ref, consent_fingerprint)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING RETURNING authority_ref, subject_ref, role, consent_ref""",
                (uuid4(), str(uuid4()), role, account_ref, consent_ref, fingerprint),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    """SELECT authority_ref, subject_ref, role, consent_ref FROM authorities
                       WHERE role = %s AND account_ref = %s AND revoked_at IS NULL FOR SHARE""",
                    (role, account_ref),
                ).fetchone()
                if row is None or row["consent_ref"] != consent_ref:
                    raise BookingError("authority_conflict", "Account authority changed or has different consent")
            return Authority(row["authority_ref"], row["subject_ref"], row["role"])

    def revoke_authority(self, authority_ref) -> bool:
        with self.transaction() as conn:
            return conn.execute(
                """UPDATE authorities SET revoked_at = clock_timestamp()
                   WHERE authority_ref = %s AND revoked_at IS NULL""", (authority_ref,),
            ).rowcount == 1

    def register_trip(self, offer: TripOffer) -> TripOffer:
        require_ref(offer.driver_ref)
        require_route(offer.origin, offer.destination)
        require_instant(offer.departure_at)
        require_instant(offer.listing_expires_at)
        require_quantity(offer.source_version, minimum=1)
        if offer.advertised_seats is not None:
            require_quantity(offer.advertised_seats)
        if offer.listing_expires_at > offer.departure_at or type(offer.verified_endpoint_order) is not bool:
            raise BookingError("invalid_offer", "Invalid listing expiry or endpoint verification")
        with self.transaction() as conn:
            inserted = conn.execute(
                """INSERT INTO trips
                   (trip_id, driver_ref, origin, destination, departure_at, listing_expires_at,
                    verified_endpoint_order, advertised_seats, source_version)
                   VALUES (%(trip_id)s, %(driver_ref)s, %(origin)s, %(destination)s, %(departure_at)s,
                           %(listing_expires_at)s, %(verified_endpoint_order)s, %(advertised_seats)s,
                           %(source_version)s)
                   ON CONFLICT DO NOTHING RETURNING trip_id""", asdict(offer),
            ).fetchone()
            if inserted is not None:
                return offer
            prior = locked_trip(conn, offer.trip_id)
            del prior["execution_version"]
            current = TripOffer(**prior)
            if current.driver_ref != offer.driver_ref:
                raise BookingError("owner_conflict", "A canonical trip's owner must remain stable")
            if current == offer or current.source_version > offer.source_version:
                return current
            if current.source_version == offer.source_version:
                raise BookingError("stale_version", "This trip version already has different values")
            if any(
                getattr(current, field) != getattr(offer, field)
                for field in ("origin", "destination", "departure_at")
            ):
                expire_trip_holds(conn, offer.trip_id, db_now(conn))
                if conn.execute(
                    """SELECT 1 FROM reservations WHERE trip_id = %s
                       AND state IN ('HELD', 'CONFIRMED', 'FULFILLED', 'NO_SHOW') LIMIT 1""",
                    (offer.trip_id,),
                ).fetchone():
                    raise BookingError("booked_trip_changed", "A trip with allocated seats cannot change its journey")
            conn.execute(
                """UPDATE trips SET origin = %(origin)s, destination = %(destination)s,
                           departure_at = %(departure_at)s, listing_expires_at = %(listing_expires_at)s,
                           verified_endpoint_order = %(verified_endpoint_order)s,
                           advertised_seats = %(advertised_seats)s, source_version = %(source_version)s
                   WHERE trip_id = %(trip_id)s""", asdict(offer),
            )
            return offer

    def inventory(self, trip_id) -> InventorySnapshot | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT trip_id, capacity, version FROM inventory WHERE trip_id = %s", (trip_id,),
            ).fetchone()
            return InventorySnapshot(**row) if row else None

    def set_inventory(self, trip_id, capacity, expected_version, authority_ref) -> InventorySnapshot:
        require_quantity(capacity)
        require_quantity(expected_version)
        with self.transaction() as conn:
            authority = active_authority(conn, authority_ref, role="DRIVER")
            trip = locked_trip(conn, trip_id)
            if trip["driver_ref"] != authority.subject_ref:
                raise BookingError("not_owner", "Only the trip owner can verify its inventory")
            previous = conn.execute(
                """SELECT authority_ref, capacity FROM inventory_commands
                   WHERE trip_id = %s AND expected_version = %s""",
                (trip_id, expected_version),
            ).fetchone()
            if previous == {"authority_ref": authority.authority_ref, "capacity": capacity}:
                return InventorySnapshot(trip["trip_id"], capacity, expected_version + 1)
            existing = conn.execute(
                "SELECT version FROM inventory WHERE trip_id = %s", (trip_id,),
            ).fetchone()
            version = existing["version"] if existing else 0
            if version != expected_version:
                raise BookingError("stale_version", "Expected inventory version does not match")
            expire_trip_holds(conn, trip_id, db_now(conn))
            if allocated(conn, trip_id) > capacity:
                raise BookingError("allocated_capacity", "Inventory cannot drop below allocated seats")
            result = conn.execute(
                """INSERT INTO inventory (trip_id, capacity, version) VALUES (%s, %s, %s)
                   ON CONFLICT (trip_id) DO UPDATE SET capacity = EXCLUDED.capacity,
                                                     version = EXCLUDED.version
                   RETURNING trip_id, capacity, version""",
                (trip_id, capacity, version + 1),
            ).fetchone()
            conn.execute(
                """INSERT INTO inventory_commands (trip_id, expected_version, authority_ref, capacity)
                   VALUES (%s, %s, %s, %s)""", (trip_id, expected_version, authority.authority_ref, capacity),
            )
            return InventorySnapshot(**result)

    def create_request(self, input, passenger_authority, idempotency_key) -> PassengerRequest:
        require_ref(idempotency_key)
        require_route(input.origin, input.destination)
        require_instant(input.window_from)
        require_instant(input.window_to)
        require_quantity(input.count, minimum=1)
        if input.window_from > input.window_to:
            raise BookingError("invalid_time", "Request window is reversed")
        with self.transaction() as conn:
            authority = active_authority(conn, passenger_authority, role="PASSENGER")
            values = asdict(input)
            created = conn.execute(
                """INSERT INTO requests (request_id, passenger_authority, idempotency_key, origin,
                                         destination, window_from, window_to, count)
                   VALUES (%(id)s, %(authority)s, %(key)s, %(origin)s, %(destination)s,
                           %(window_from)s, %(window_to)s, %(count)s)
                   ON CONFLICT DO NOTHING RETURNING request_id""",
                {**values, "id": uuid4(), "authority": authority.authority_ref, "key": idempotency_key},
            ).fetchone()
            if created:
                return PassengerRequest(
                    created["request_id"], authority.authority_ref, **values, state="REQUESTED",
                )
            existing = conn.execute(
                """SELECT request_id, origin, destination, window_from, window_to, count FROM requests
                   WHERE passenger_authority = %s AND idempotency_key = %s""",
                (authority.authority_ref, idempotency_key),
            ).fetchone()
            request_id = existing.pop("request_id")
            if existing != values:
                raise BookingError("idempotency_conflict", "This request key has different inputs")
            return PassengerRequest(**conn.execute(REQUEST_VIEW, (request_id,)).fetchone())

    def get_request(self, request_id) -> PassengerRequest:
        with self.transaction() as conn:
            return PassengerRequest(**require_row(
                conn.execute(REQUEST_VIEW, (request_id,)).fetchone(),
                "unknown_request", "Unknown passenger request",
            ))

    def propose(self, request_id) -> list[MatchProposal]:
        with self.transaction() as conn:
            request = locked_request(conn, request_id)
            now = db_now(conn)
            rows = conn.execute(
                """SELECT %(request_id)s AS request_id, trip.trip_id, trip.departure_at,
                          inventory.capacity - used.seats AS available_seats,
                          inventory.version AS inventory_version
                   FROM trips AS trip JOIN inventory USING (trip_id)
                   CROSS JOIN LATERAL (
                       SELECT COALESCE(SUM(count), 0) AS seats
                       FROM reservations WHERE trip_id = trip.trip_id
                         AND (state IN ('CONFIRMED', 'FULFILLED', 'NO_SHOW')
                              OR (state = 'HELD' AND expires_at > %(now)s))
                   ) AS used
                   WHERE trip.verified_endpoint_order
                     AND EXISTS (
                         SELECT 1 FROM authorities WHERE role = 'DRIVER' AND revoked_at IS NULL
                           AND subject_ref = trip.driver_ref
                     )
                     AND trip.origin = %(origin)s AND trip.destination = %(destination)s
                     AND trip.departure_at BETWEEN %(window_from)s AND %(window_to)s
                     AND trip.listing_expires_at > %(now)s
                     AND inventory.capacity - used.seats >= %(count)s
                   ORDER BY trip.departure_at, trip.trip_id""", {**request, "now": now},
            ).fetchall()
            for row in rows:
                conn.execute(
                    "INSERT INTO proposals (request_id, trip_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (request_id, row["trip_id"]),
                )
            return [MatchProposal(**row) for row in rows]

    def hold(self, trip_id, request_id, count, idempotency_key) -> Reservation:
        require_quantity(count, minimum=1)
        require_ref(idempotency_key)
        with self.transaction() as conn:
            request = locked_request(conn, request_id)
            driver = conn.execute(
                """SELECT authority.authority_ref FROM authorities AS authority JOIN trips AS trip
                     ON authority.subject_ref = trip.driver_ref
                   WHERE trip.trip_id = %s AND authority.role = 'DRIVER'
                     AND authority.revoked_at IS NULL FOR SHARE OF authority""", (trip_id,),
            ).fetchone()
            trips = conn.execute(
                """SELECT *, trip_id = %(trip_id)s AS requested FROM trips
                   WHERE trip_id = %(trip_id)s OR trip_id IN (
                       SELECT trip_id FROM reservations WHERE request_id = %(request_id)s AND state = 'HELD'
                   )
                   ORDER BY trip_id FOR NO KEY UPDATE""", {"trip_id": trip_id, "request_id": request_id},
            ).fetchall()
            trip = require_row(
                next((row for row in trips if row["requested"]), None), "unknown_trip", "Unknown trip",
            )
            now = db_now(conn)
            for locked in trips:
                expire_trip_holds(conn, locked["trip_id"], now)
            existing = conn.execute(
                f"""SELECT {RESERVATION_FIELDS} FROM reservations
                    WHERE request_id = %s AND idempotency_key = %s""",
                (request_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if existing["trip_id"] != trip["trip_id"] or existing["count"] != count:
                    raise BookingError("idempotency_conflict", "This hold key has different inputs")
                return Reservation(**existing)
            if driver is None:
                raise BookingError("invalid_authority", "The trip's driver has no current authority")
            if conn.execute(
                """SELECT 1 FROM reservations WHERE request_id = %s
                   AND state IN ('HELD', 'CONFIRMED', 'FULFILLED', 'NO_SHOW') LIMIT 1""",
                (request_id,),
            ).fetchone():
                raise BookingError("already_reserved", "This request already has an active reservation")
            if count != request["count"]:
                raise BookingError("invalid_count", "The hold must cover the full request party")
            proposal = conn.execute(
                "SELECT 1 FROM proposals WHERE request_id = %s AND trip_id = %s",
                (request_id, trip_id),
            ).fetchone()
            if (
                not proposal or not trip["verified_endpoint_order"] or now >= trip["listing_expires_at"]
                or trip["origin"] != request["origin"] or trip["destination"] != request["destination"]
                or not request["window_from"] <= trip["departure_at"] <= request["window_to"]
            ):
                raise BookingError("unavailable_match", "This endpoint match is unavailable")
            inventory = conn.execute("SELECT capacity FROM inventory WHERE trip_id = %s", (trip_id,)).fetchone()
            if inventory is None or inventory["capacity"] - allocated(conn, trip_id) < count:
                raise BookingError("insufficient_capacity", "The verified inventory has too few seats")
            row = conn.execute(
                f"""INSERT INTO reservations
                    (reservation_id, trip_id, request_id, idempotency_key, count, state, version,
                     created_at, expires_at)
                    VALUES (%s, %s, %s, %s, %s, 'HELD', 1, %s, %s + interval '10 minutes')
                    RETURNING {RESERVATION_FIELDS}""",
                (uuid4(), trip_id, request_id, idempotency_key, count, now, now),
            ).fetchone()
            enqueue_transition(conn, row, now)
            return Reservation(**row)

    def get_reservation(self, reservation_id) -> Reservation:
        with self.transaction() as conn:
            return Reservation(**reservation_row(conn, reservation_id))

    def confirm(self, reservation_id, authority_ref) -> Reservation:
        with self.transaction() as conn:
            authority = active_authority(conn, authority_ref)
            reservation, trip = reservation_with_trip_lock(conn, reservation_id)
            role = participant_role(conn, authority, reservation, trip)
            now = db_now(conn)
            if reservation["state"] == "HELD" and reservation["expires_at"] <= now:
                return transition(conn, reservation_id, "EXPIRED", now)
            if reservation["state"] in ("CONFIRMED", "EXPIRED", "FULFILLED", "NO_SHOW"):
                return Reservation(**reservation)
            if reservation["state"] != "HELD":
                raise BookingError("reservation_closed", "This reservation can no longer be confirmed")
            field = "driver_accepted" if role == "DRIVER" else "passenger_accepted"
            if reservation[field]:
                return Reservation(**reservation)
            row = conn.execute(
                f"""UPDATE reservations
                    SET {field} = true, version = version + 1,
                        state = CASE WHEN driver_accepted OR passenger_accepted
                                     THEN 'CONFIRMED' ELSE 'HELD' END
                    WHERE reservation_id = %s RETURNING {RESERVATION_FIELDS}""",
                (reservation_id,),
            ).fetchone()
            if row["state"] == "CONFIRMED":
                enqueue_transition(conn, row, now)
            return Reservation(**row)

    def expire_holds(self, *, limit=100) -> int:
        require_quantity(limit, minimum=1)
        with self.transaction() as conn:
            trips = conn.execute(
                """SELECT DISTINCT trip_id FROM reservations
                   WHERE state = 'HELD' AND expires_at <= clock_timestamp()
                   ORDER BY trip_id LIMIT %s""", (limit,),
            ).fetchall()
        expired = 0
        for trip in trips:
            with self.transaction() as conn:
                locked_trip(conn, trip["trip_id"])
                expired += expire_trip_holds(conn, trip["trip_id"], db_now(conn))
        return expired

    def cancel(self, reservation_id, authority_ref, idempotency_key) -> Reservation:
        require_ref(idempotency_key)
        with self.transaction() as conn:
            authority = active_authority(conn, authority_ref)
            reservation, trip = reservation_with_trip_lock(conn, reservation_id)
            role = participant_role(conn, authority, reservation, trip, allow_admin=True)
            now = db_now(conn)
            if reservation["state"] == "HELD" and reservation["expires_at"] <= now:
                return transition(conn, reservation_id, "EXPIRED", now)
            if reservation["state"] in ("CANCELLED", "EXPIRED"):
                return Reservation(**reservation)
            if reservation["state"] not in ("HELD", "CONFIRMED"):
                raise BookingError("reservation_closed", "This reservation can no longer be cancelled")
            return cancel_reservation(conn, reservation, now, role, "ACTOR", idempotency_key)

    def deliver_notification(self, send, *, max_attempts=5, reservation_id=None) -> bool:
        require_quantity(max_attempts, minimum=1)
        with self.transaction() as conn:
            return deliver(conn, send, max_attempts, reservation_id)

    def verify_execution_evidence(self, trip_id, reservation_id, outcome, actor_ref, evidence_ref) -> bool:
        with self.transaction() as conn:
            return verify_evidence(conn, trip_id, reservation_id, outcome, actor_ref, evidence_ref)

    def record_execution(self, trip_id, outcome, actor_ref, evidence_ref, expected_version) -> ExecutionReceipt:
        with self.transaction() as conn:
            return record(conn, trip_id, outcome, actor_ref, evidence_ref, expected_version)

    def open_dispute(self, reservation_id, authority_ref, reason, idempotency_key) -> SupportDispute:
        with self.transaction() as conn:
            return open_dispute(conn, reservation_id, authority_ref, reason, idempotency_key)

    def admin_snapshot(self, *, limit=100, reservation_id=None):
        if type(limit) is not int or not 1 <= limit <= 250:
            raise ValueError("invalid_limit")
        with self.transaction() as conn:
            trips = conn.execute("""SELECT t.trip_id,t.origin,t.destination,t.departure_at,t.listing_expires_at,
                    t.advertised_seats,t.execution_version,i.capacity AS verified_seats,i.version AS inventory_version,
                    COALESCE(sum(r.count) FILTER (WHERE r.state IN ('HELD','CONFIRMED')),0) AS allocated_seats,
                    count(r.reservation_id) FILTER (WHERE r.state='HELD') AS active_holds
                FROM trips t LEFT JOIN inventory i USING (trip_id)
                LEFT JOIN reservations r USING (trip_id)
                GROUP BY t.trip_id,i.capacity,i.version ORDER BY t.departure_at DESC LIMIT %s""", (limit,)).fetchall()
            reservations = conn.execute("""SELECT r.reservation_id,r.trip_id,r.count,r.state,r.version,
                    r.expires_at,r.driver_accepted,r.passenger_accepted,
                    EXISTS(SELECT 1 FROM execution_receipts e WHERE e.reservation_id=r.reservation_id) AS executed,
                    (SELECT count(*) FROM disputes d WHERE d.reservation_id=r.reservation_id) AS disputes,
                    (SELECT count(*) FROM notification_outbox n WHERE n.reservation_id=r.reservation_id
                       AND n.delivered_at IS NULL AND n.failed_at IS NULL) AS notifications_pending,
                    (SELECT count(*) FROM notification_outbox n WHERE n.reservation_id=r.reservation_id
                       AND n.failed_at IS NOT NULL) AS notifications_failed
                FROM reservations r WHERE (%s::uuid IS NULL OR r.reservation_id=%s)
                ORDER BY r.created_at DESC LIMIT %s""", (reservation_id, reservation_id, limit)).fetchall()
            challenges = conn.execute("""SELECT c.challenge_id,c.revision,c.expires_at,c.review_state,
                    (c.authority_ref IS NOT NULL) AS verified,
                    (s.challenge_id IS NOT NULL) AS proof_reviewed
                FROM driver_challenges c LEFT JOIN driver_review_stages s
                  ON s.challenge_id=c.challenge_id AND s.reviewed_revision=c.revision
                ORDER BY c.expires_at DESC LIMIT %s""", (limit,)).fetchall()
            requests = conn.execute("""SELECT r.request_id,r.origin,r.destination,r.window_from,r.window_to,r.count,
                    count(p.trip_id) AS proposal_count,
                    b.state AS reservation_state,b.version AS reservation_version,b.expires_at AS hold_expires_at
                FROM requests r LEFT JOIN proposals p USING (request_id)
                LEFT JOIN LATERAL (SELECT state,version,expires_at FROM reservations x
                    WHERE x.request_id=r.request_id ORDER BY created_at DESC LIMIT 1) b ON true
                WHERE r.erased_at IS NULL GROUP BY r.request_id,b.state,b.version,b.expires_at
                ORDER BY r.request_id DESC LIMIT %s""", (limit,)).fetchall()
            actions = conn.execute("""SELECT actor_ref,action,target_ref,expected_version,new_version,reason_code,occurred_at
                FROM admin_action_audit WHERE (%s::text IS NULL OR target_ref=%s)
                ORDER BY occurred_at DESC LIMIT %s""",
                (str(reservation_id) if reservation_id else None,
                 str(reservation_id) if reservation_id else None, limit)).fetchall()
        return {"trips": [dict(row) for row in trips], "bookings": [dict(row) for row in reservations],
                "requests": [dict(row) for row in requests],
                "driver_challenges": [dict(row) for row in challenges],
                "admin_actions": [{**dict(row), "actor_ref": opaque_actor_ref("booking", row["actor_ref"])}
                                  for row in actions]}

    def admin_audit_snapshot(self, limit=200):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise BookingError("invalid_limit", "Audit row limit is outside its bound")
        with self.transaction() as conn:
            rows = conn.execute("""SELECT actor_ref,action,target_ref,expected_version,new_version,
                    reason_code,occurred_at FROM admin_action_audit
                ORDER BY occurred_at DESC,audit_id DESC LIMIT %s""", (limit,)).fetchall()
        return [{**dict(row), "actor_ref": opaque_actor_ref("booking", row["actor_ref"]),
                 "occurred_at": row["occurred_at"].isoformat()} for row in rows]

    def prune_admin_action_audit(self, *, retention_days, batch_size=1000):
        if (type(retention_days) is not int or not 30 <= retention_days <= 3650
                or type(batch_size) is not int or not 1 <= batch_size <= 1000):
            raise BookingError("invalid_retention", "Audit retention or batch size is outside its bound")
        with self.transaction() as conn:
            return conn.execute("SELECT booking.prune_admin_action_audit(%s,%s)",
                                (retention_days, batch_size)).fetchone()["prune_admin_action_audit"]

    def stage_driver_challenge(self, challenge_id, driver_ref, account_ref, review_ref, expires_at):
        """Register server-verified driver proof for owner review without issuing authority."""
        require_ref(account_ref)
        require_ref(review_ref)
        with self.transaction() as conn:
            conn.execute("INSERT INTO driver_subjects(subject_ref) VALUES (%s) ON CONFLICT DO NOTHING", (driver_ref,))
            subject = conn.execute("SELECT * FROM driver_subjects WHERE subject_ref=%s FOR UPDATE", (driver_ref,)).fetchone()
            existing = conn.execute("SELECT * FROM driver_challenges WHERE challenge_id=%s", (challenge_id,)).fetchone()
            expected = {"subject_ref": driver_ref, "account_ref": account_ref,
                        "review_ref": review_ref, "expires_at": expires_at}
            if existing:
                if all(existing[key] == value for key, value in expected.items()) and existing["review_state"] == "PENDING":
                    return
                raise BookingError("challenge_conflict", "Challenge already has different proof")
            revision = conn.execute("UPDATE driver_subjects SET challenge_revision=challenge_revision+1 "
                                    "WHERE subject_ref=%s RETURNING challenge_revision", (driver_ref,)).fetchone()["challenge_revision"]
            conn.execute("""INSERT INTO driver_challenges
                (challenge_id,subject_ref,account_ref,review_ref,expires_at,revision,review_state)
                VALUES (%s,%s,%s,%s,%s,%s,'PENDING')""",
                (challenge_id, driver_ref, account_ref, review_ref, expires_at, revision))

    def admin_review_driver_challenge(self, challenge_id, *, actor, expected_revision, reason_code, decision):
        import re
        if (not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", reason_code)
                or decision not in {"APPROVE", "REJECT"}):
            raise BookingError("invalid_review", "A bounded reason code is required")
        with self.transaction() as conn:
            challenge = conn.execute("SELECT * FROM driver_challenges WHERE challenge_id=%s", (challenge_id,)).fetchone()
            if challenge is None:
                raise BookingError("invalid_challenge", "No challenge matches")
            subject = conn.execute("SELECT * FROM driver_subjects WHERE subject_ref=%s FOR UPDATE",
                                   (challenge["subject_ref"],)).fetchone()
            challenge = conn.execute("SELECT * FROM driver_challenges WHERE challenge_id=%s FOR UPDATE",
                                     (challenge_id,)).fetchone()
            if challenge["revision"] != expected_revision:
                raise BookingError("stale_version", "Expected challenge version does not match")
            proof_fingerprint = sha256(challenge["review_ref"].encode()).digest()
            prior = conn.execute("""SELECT actor_ref,reason_code,proof_fingerprint,decision FROM driver_review_stages
                WHERE challenge_id=%s AND reviewed_revision=%s""", (challenge_id, expected_revision)).fetchone()
            if prior:
                if (opaque_actor_ref("booking", prior["actor_ref"]), prior["reason_code"],
                        bytes(prior["proof_fingerprint"])) != (
                    opaque_actor_ref("booking", actor), reason_code, proof_fingerprint,
                ) or prior["decision"] != decision:
                    raise BookingError("challenge_conflict", "Challenge proof was reviewed with another decision")
                return {"challenge_id": str(challenge_id), "revision": expected_revision,
                        "status": "REVIEWED_" + decision, "replayed": True}
            if subject["challenge_revision"] != expected_revision:
                raise BookingError("stale_version", "Expected challenge version does not match")
            if challenge["review_state"] != "PENDING" or challenge["authority_ref"] is not None:
                raise BookingError("challenge_decided", "Only a fresh pending challenge may be reviewed")
            if db_now(conn) >= challenge["expires_at"]:
                raise BookingError("invalid_challenge", "The challenge has expired")
            conn.execute("""INSERT INTO driver_review_stages
                (challenge_id,reviewed_revision,actor_ref,reason_code,proof_fingerprint,decision)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                (challenge_id, expected_revision, opaque_actor_ref("booking", actor), reason_code,
                 proof_fingerprint, decision))
            conn.execute("UPDATE driver_challenges SET review_state=%s WHERE challenge_id=%s",
                         ("APPROVED" if decision == "APPROVE" else "REJECTED", challenge_id))
            conn.execute("""INSERT INTO admin_action_audit
                (audit_id,actor_ref,action,target_ref,expected_version,new_version,reason_code)
                VALUES (%s,%s,'DRIVER_PROOF_REVIEWED',%s,%s,%s,%s)""",
                (uuid4(), opaque_actor_ref("booking", actor), str(challenge_id), expected_revision,
                 expected_revision, reason_code))
            return {"challenge_id": str(challenge_id), "revision": expected_revision,
                    "status": "REVIEWED_" + decision, "replayed": False}

    def admin_open_dispute(self, reservation_id, *, actor, expected_version, reason, idempotency_key):
        from .database import active_authority, reservation_with_trip_lock
        from .execution import open_dispute
        authority = self.grant_admin("safarhub-admin-support")
        with self.transaction() as conn:
            active_authority(conn, authority.authority_ref, role="ADMIN")
            reservation, _trip = reservation_with_trip_lock(conn, reservation_id)
            existing = conn.execute("SELECT dispute_id,reservation_id,reason,opened_at FROM disputes "
                                    "WHERE reservation_id=%s AND actor_role='ADMIN' AND idempotency_key=%s",
                                    (reservation_id, idempotency_key)).fetchone()
            if existing:
                if existing["reason"] != reason:
                    raise BookingError("idempotency_conflict", "Idempotency key has different inputs")
                from .models import SupportDispute
                return SupportDispute(**existing)
            if reservation["version"] != expected_version:
                raise BookingError("stale_version", "Expected reservation version does not match")
            dispute = open_dispute(conn, reservation_id, authority.authority_ref, reason, idempotency_key)
            conn.execute("""INSERT INTO admin_action_audit
                (audit_id,actor_ref,action,target_ref,expected_version,new_version,reason_code)
                VALUES (%s,%s,'DISPUTE_OPENED',%s,%s,%s,%s)""",
                (uuid4(), opaque_actor_ref("booking", actor), str(reservation_id), expected_version,
                 reservation["version"], reason))
            return dispute

    def erase_passenger(self, passenger_authority) -> int:
        with self.transaction() as conn:
            return erase(conn, passenger_authority)


