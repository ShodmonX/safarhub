import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from psycopg.conninfo import make_conninfo

from .models import BookingError, RequestInput, TripOffer
from .store import BookingStore


def configured_dsn():
    if dsn_file := os.environ.get("BOOKING_DSN_FILE"):
        return Path(dsn_file).read_text().strip()
    if dsn := os.environ.get("BOOKING_DSN"):
        return dsn
    user = os.environ.get("BOOKING_DB_USER")
    password_file = os.environ.get("BOOKING_DB_PASSWORD_FILE")
    if not user or not password_file:
        raise ValueError("Set BOOKING_DSN, BOOKING_DSN_FILE, or BOOKING_DB_USER and BOOKING_DB_PASSWORD_FILE")
    return make_conninfo(
        host=os.environ.get("BOOKING_DB_HOST", "postgres"),
        dbname=os.environ.get("BOOKING_DB_NAME", "safarhub"),
        user=user,
        password=Path(password_file).read_text().strip(),
    )


def demo(store):
    """Run a synthetic flow through the same commands that integrated callers use."""
    now = datetime.now(UTC)
    challenge = uuid4()
    driver_account, review, subject = (f"synthetic-{uuid4()}" for _ in range(3))
    store.approve_driver_challenge(challenge, subject, driver_account, review, now + timedelta(minutes=5))
    owner = store.verify_driver(challenge, driver_account, review)
    offer = TripOffer(
        uuid4(), owner.subject_ref, "synthetic:origin", "synthetic:destination",
        now + timedelta(hours=1), now + timedelta(minutes=45), True,
    )
    store.register_trip(offer)
    store.set_inventory(offer.trip_id, 1, 0, owner.authority_ref)
    passenger = store.grant_passenger(f"synthetic-{uuid4()}", f"synthetic-{uuid4()}")
    request = store.create_request(
        RequestInput(offer.origin, offer.destination, now, now + timedelta(hours=2), 1),
        passenger.authority_ref, "synthetic-request",
    )
    store.propose(request.request_id)
    proposed = store.get_request(request.request_id)
    held = store.hold(offer.trip_id, request.request_id, 1, "synthetic-hold")
    store.confirm(held.reservation_id, passenger.authority_ref)
    confirmed = store.confirm(held.reservation_id, owner.authority_ref)
    notifications = []
    while store.deliver_notification(notifications.append, reservation_id=confirmed.reservation_id):
        pass
    return {
        "trip_id": str(offer.trip_id),
        "request_id": str(request.request_id),
        "reservation_id": str(confirmed.reservation_id),
        "states": [request.state, proposed.state, held.state, confirmed.state],
        "notifications": [
            {"type": event.event_type, "event_id": str(event.event_id)}
            for event in notifications
        ],
    }


def stage_driver_proof(store, *, driver_ref, account_ref, proof_ref, expires_in=600):
    if type(expires_in) is not int or not 30 <= expires_in <= 3600:
        raise ValueError("Proof expiry must be between 30 and 3600 seconds")
    challenge_id = uuid4()
    store.stage_driver_challenge(challenge_id, driver_ref, account_ref, proof_ref,
                                 datetime.now(UTC) + timedelta(seconds=expires_in))
    return challenge_id


def main():
    parser = argparse.ArgumentParser(prog="safarhub_booking")
    parser.add_argument("command", choices=("migrate", "expire-holds", "demo", "admin-server",
                                             "stage-driver-proof", "stage-driver-proof-demo",
                                             "prune-admin-audit"))
    parser.add_argument("--driver-ref")
    parser.add_argument("--account-ref")
    parser.add_argument("--proof-ref")
    parser.add_argument("--expires-in", type=int, default=600)
    args = parser.parse_args()
    if args.command in {"demo", "stage-driver-proof", "stage-driver-proof-demo"} \
            and os.environ.get("SAFARHUB_ENV") not in ("dev", "test"):
        parser.error("Synthetic and staged booking commands require SAFARHUB_ENV=dev or test")
    try:
        dsn = configured_dsn()
    except (ValueError, OSError) as error:
        parser.error(str(error))
    if args.command == "migrate":
        BookingStore.migrate(dsn, app_role=os.environ.get("BOOKING_DB_APP_ROLE"))
    elif args.command == "expire-holds":
        print(json.dumps({"expired": BookingStore(dsn).expire_holds()}))
    elif args.command in {"stage-driver-proof", "stage-driver-proof-demo"}:
        if args.command == "stage-driver-proof-demo":
            args.driver_ref, args.account_ref, args.proof_ref = (
                f"synthetic-{uuid4()}" for _ in range(3)
            )
        if not args.driver_ref or not args.account_ref or not args.proof_ref:
            parser.error("stage-driver-proof requires opaque --driver-ref, --account-ref, and --proof-ref values")
        try:
            challenge_id = stage_driver_proof(
                BookingStore(dsn), driver_ref=args.driver_ref, account_ref=args.account_ref,
                proof_ref=args.proof_ref, expires_in=args.expires_in,
            )
        except (ValueError, BookingError) as error:
            parser.error(str(error))
        print(json.dumps({"challenge_id": str(challenge_id), "status": "PENDING"}))
    elif args.command == "prune-admin-audit":
        try:
            retention_days = int(os.environ.get("BOOKING_ADMIN_AUDIT_RETENTION_DAYS", "365"))
            batch_size = int(os.environ.get("BOOKING_ADMIN_AUDIT_RETENTION_BATCH", "1000"))
            deleted = BookingStore(dsn).prune_admin_action_audit(
                retention_days=retention_days, batch_size=batch_size,
            )
        except (ValueError, BookingError) as error:
            parser.error(str(error))
        print(json.dumps({"deleted": deleted, "retention_days": retention_days,
                          "batch_size": batch_size}))
    elif args.command == "admin-server":
        from psycopg import connect as pg_connect
        from safarhub_contracts.internal_http import serve
        from .admin_api import dispatch
        owner = BookingStore(dsn)
        def ready():
            with pg_connect(dsn) as db:
                return db.execute("SELECT to_regclass('booking.trips')").fetchone()[0] is not None
        serve(lambda path, payload, header: dispatch(path, payload, header, owner), port=8080, ready=ready)
    else:
        print(json.dumps(demo(BookingStore(dsn))))


if __name__ == "__main__":
    main()
