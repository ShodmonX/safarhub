from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import os
import subprocess
import sys
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from safarhub_booking import BookingError, BookingStore, RequestInput, TripOffer


@pytest.fixture
def store(database):
    BookingStore.migrate(database)
    return BookingStore(database)


def driver(store, subject=None):
    challenge_id = uuid4()
    subject = subject or uuid4().hex
    account = uuid4().hex
    review = uuid4().hex
    store.approve_driver_challenge(
        challenge_id, subject, account, review, datetime.now(UTC) + timedelta(minutes=20),
    )
    return store.verify_driver(challenge_id, account, review)


def trip(store, owner, *, ordered=True, expires_at=None):
    offer = TripOffer(
        uuid4(), owner.subject_ref, "uz:tashkent", "uz:samarkand",
        datetime.now(UTC) + timedelta(hours=1),
        expires_at or datetime.now(UTC) + timedelta(minutes=45), ordered, 17,
    )
    store.register_trip(offer)
    return offer


def passenger(store, offer, *, seats=1, reverse=False, outside_window=False):
    authority = store.grant_passenger(uuid4().hex, uuid4().hex)
    start = offer.departure_at + timedelta(minutes=30 if outside_window else -5)
    end = start + timedelta(hours=2 if outside_window else 1)
    origin, destination = offer.origin, offer.destination
    if reverse:
        origin, destination = destination, origin
    request_input = RequestInput(origin, destination, start, end, seats)
    request = store.create_request(request_input, authority.authority_ref, "request")
    assert store.create_request(request_input, authority.authority_ref, "request") == request
    return authority, request


def bookable(store, capacity=1):
    owner = driver(store)
    offer = trip(store, owner)
    store.set_inventory(offer.trip_id, capacity, 0, owner.authority_ref)
    return owner, offer


def proposed(store, offer):
    person, request = passenger(store, offer)
    proposals = store.propose(request.request_id)
    assert offer.trip_id in {proposal.trip_id for proposal in proposals}
    return person, request


def release_departure_and_listing(store, offer):
    # Move the lifecycle forward without making wall-clock sleeps part of the suite.
    with psycopg.connect(store.dsn) as conn:
        conn.execute(
            """UPDATE booking.trips SET departure_at = now() - interval '1 minute',
                   listing_expires_at = now() - interval '2 minutes' WHERE trip_id = %s""",
            (offer.trip_id,),
        )


def test_review_bound_to_challenge_and_driver_owns_inventory(store):
    challenge = uuid4()
    expiration = datetime.now(UTC) + timedelta(minutes=10)
    store.approve_driver_challenge(challenge, "owner", "owner-account", "owner-review", expiration)
    with pytest.raises(BookingError, match="challenge"):
        store.verify_driver(challenge, "attacker-account", "owner-review")
    with pytest.raises(BookingError, match="challenge"):
        store.verify_driver(challenge, "owner-account", "unreviewed")
    owner = store.verify_driver(challenge, "owner-account", "owner-review")
    assert store.verify_driver(challenge, "owner-account", "owner-review") == owner
    offer = trip(store, owner)
    assert store.inventory(offer.trip_id) is None
    other = driver(store)
    with pytest.raises(BookingError, match="owner"):
        store.set_inventory(offer.trip_id, 5, 0, other.authority_ref)
    result = store.set_inventory(offer.trip_id, 5, 0, owner.authority_ref)
    assert result.capacity == 5
    assert result.version == 1
    assert store.set_inventory(offer.trip_id, 5, 0, owner.authority_ref) == result
    assert store.set_inventory(str(offer.trip_id), 5, 0, owner.authority_ref) == result
    with pytest.raises(BookingError, match="version"):
        store.set_inventory(offer.trip_id, 6, 0, owner.authority_ref)
    replacement = driver(store, owner.subject_ref)
    with pytest.raises(BookingError, match="authority"):
        store.set_inventory(offer.trip_id, 5, 0, owner.authority_ref)
    assert store.set_inventory(offer.trip_id, 6, 1, replacement.authority_ref).version == 2


def test_matching_checks_verified_inventory_order_and_passenger_window(store):
    owner = driver(store)
    unverified = trip(store, owner)
    unordered = trip(store, owner, ordered=False)
    expired = trip(store, owner, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    eligible = trip(store, owner)
    for offer in (unordered, expired, eligible):
        store.set_inventory(offer.trip_id, 1, 0, owner.authority_ref)
    _, request = passenger(store, unverified)
    assert request.state == "REQUESTED"
    assert [item.trip_id for item in store.propose(request.request_id)] == [eligible.trip_id]
    assert store.get_request(request.request_id).state == "PROPOSED"
    _, reversed_route = passenger(store, eligible, reverse=True)
    _, wrong_time = passenger(store, eligible, outside_window=True)
    _, too_many_seats = passenger(store, eligible, seats=2)
    for unmatched in (reversed_route, wrong_time, too_many_seats):
        assert store.propose(unmatched.request_id) == []


def test_concurrent_requests_allocate_the_last_seat_once(store):
    owner, offer = bookable(store)
    requests = [proposed(store, offer)[1] for _ in range(2)]
    ready = Barrier(2)

    def hold(request):
        ready.wait(timeout=5)
        try:
            return store.hold(offer.trip_id, request.request_id, 1, "last-seat")
        except BookingError as error:
            assert error.code == "insufficient_capacity"
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(hold, requests))
    winner, = [result for result in results if result is not None]
    assert winner.expires_at - winner.created_at == timedelta(minutes=10)
    assert store.hold(offer.trip_id, winner.request_id, 1, "last-seat") == winner
    with pytest.raises(BookingError, match="allocated"):
        store.set_inventory(offer.trip_id, 0, 1, owner.authority_ref)


def test_confirmation_and_expiry_race_releases_capacity_once(store):
    owner, offer = bookable(store)
    person, request = proposed(store, offer)
    held = store.hold(offer.trip_id, request.request_id, 1, "hold")
    assert store.confirm(held.reservation_id, owner.authority_ref).state == "HELD"
    with psycopg.connect(store.dsn) as conn:
        conn.execute(
            """UPDATE booking.reservations SET created_at = now() - interval '11 minutes',
                expires_at = now() - interval '1 minute' WHERE reservation_id = %s""",
            (held.reservation_id,),
        )
    ready = Barrier(2)

    def second_confirmation():
        ready.wait(timeout=5)
        return store.confirm(held.reservation_id, person.authority_ref)

    with ThreadPoolExecutor(2) as pool:
        second = pool.submit(second_confirmation)
        ready.wait(timeout=5)
        swept = store.expire_holds()
        assert second.result(timeout=5).state == "EXPIRED"
    assert swept in (0, 1)
    assert store.expire_holds() == 0
    _, replacement = proposed(store, offer)
    assert store.hold(offer.trip_id, replacement.request_id, 1, "hold").state == "HELD"
    notifications = []
    while store.deliver_notification(notifications.append):
        pass
    assert sum(item.event_type == "reservation.expired.v1" for item in notifications) == 1
    assert not any(item.event_type == "reservation.confirmed.v1" for item in notifications)


def test_cancellation_is_idempotent_and_notification_retries_with_same_event_id(store):
    owner, offer = bookable(store)
    person, request = proposed(store, offer)
    held = store.hold(offer.trip_id, request.request_id, 1, "hold")
    assert store.confirm(held.reservation_id, person.authority_ref).state == "HELD"
    assert store.confirm(held.reservation_id, owner.authority_ref).state == "CONFIRMED"
    cancelled = store.cancel(held.reservation_id, person.authority_ref, "cancel")
    assert cancelled.state == "CANCELLED"
    assert store.cancel(held.reservation_id, person.authority_ref, "cancel") == cancelled
    _, replacement = proposed(store, offer)
    assert store.hold(offer.trip_id, replacement.request_id, 1, "hold").state == "HELD"
    failures, delivered = [], []

    def fail(message):
        failures.append(message)
        raise OSError("temporary notification failure")

    while store.deliver_notification(fail, max_attempts=3):
        pass
    with psycopg.connect(store.dsn) as conn:
        conn.execute(
            """UPDATE booking.notification_outbox SET next_attempt_at = now()
                WHERE delivered_at IS NULL AND failed_at IS NULL""",
        )
    while store.deliver_notification(delivered.append, max_attempts=3):
        pass
    assert {item.event_id for item in failures} == {item.event_id for item in delivered}
    cancellation, = [item for item in delivered if item.event_type == "reservation.cancelled.v1"]
    assert cancellation.payload["refund_required"] is False
    assert store.deliver_notification(delivered.append) is False


def test_fulfillment_requires_verification_and_survives_listing_expiry(store):
    owner, offer = bookable(store)
    person, request = proposed(store, offer)
    hold = store.hold(offer.trip_id, request.request_id, 1, "hold")
    store.confirm(hold.reservation_id, owner.authority_ref)
    assert store.confirm(hold.reservation_id, person.authority_ref).state == "CONFIRMED"
    release_departure_and_listing(store, offer)
    assert store.get_reservation(hold.reservation_id).state == "CONFIRMED"
    evidence = uuid4().hex
    assert not store.verify_execution_evidence(
        offer.trip_id, hold.reservation_id, "FULFILLED", owner.authority_ref, evidence,
    )
    with pytest.raises(BookingError, match="Verified"):
        store.record_execution(offer.trip_id, "FULFILLED", owner.authority_ref, evidence, 0)
    outsider = store.grant_passenger(uuid4().hex, uuid4().hex)
    with pytest.raises(BookingError, match="participant"):
        store.verify_execution_evidence(
            offer.trip_id, hold.reservation_id, "FULFILLED", outsider.authority_ref, evidence,
        )
    assert store.verify_execution_evidence(
        offer.trip_id, hold.reservation_id, "FULFILLED", person.authority_ref, evidence,
    )
    receipt = store.record_execution(offer.trip_id, "FULFILLED", owner.authority_ref, evidence, 0)
    assert receipt.version == 1
    assert store.record_execution(offer.trip_id, "FULFILLED", owner.authority_ref, evidence, 0) == receipt
    assert store.get_request(request.request_id).state == "FULFILLED"
    assert store.open_dispute(hold.reservation_id, person.authority_ref, "OUTCOME", "case").reason == "OUTCOME"
    assert store.open_dispute(hold.reservation_id, person.authority_ref, "OUTCOME", "case") == (
        store.open_dispute(hold.reservation_id, person.authority_ref, "OUTCOME", "case")
    )


def test_erasure_scrubs_contact_mapping_and_releases_pending_seats(store):
    _, offer = bookable(store)
    person, request = proposed(store, offer)
    hold = store.hold(offer.trip_id, request.request_id, 1, "hold")
    assert store.erase_passenger(person.authority_ref) == 1
    assert store.erase_passenger(person.authority_ref) == 0
    erased = store.get_request(request.request_id)
    assert erased.state == "ERASED"
    assert erased.origin is None and erased.destination is None
    assert erased.window_from is None and erased.window_to is None
    assert erased.passenger_authority is None
    assert store.get_reservation(hold.reservation_id).state == "CANCELLED"
    with pytest.raises(BookingError, match="authority"):
        store.confirm(hold.reservation_id, person.authority_ref)
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute(
            "SELECT account_ref, consent_ref FROM booking.authorities WHERE authority_ref = %s",
            (person.authority_ref,),
        ).fetchone() == (None, None)
    proposed(store, offer)


def test_revoked_driver_cannot_confirm_or_accept_new_holds(store):
    owner, offer = bookable(store, capacity=2)
    first_person, first_request = proposed(store, offer)
    _, second_request = proposed(store, offer)
    held = store.hold(offer.trip_id, first_request.request_id, 1, "hold")
    assert store.confirm(held.reservation_id, first_person.authority_ref).state == "HELD"
    assert store.revoke_authority(owner.authority_ref)
    assert not store.revoke_authority(owner.authority_ref)
    with pytest.raises(BookingError, match="authority"):
        store.confirm(held.reservation_id, owner.authority_ref)
    assert store.propose(second_request.request_id) == []
    with pytest.raises(BookingError, match="authority"):
        store.hold(offer.trip_id, second_request.request_id, 1, "hold")
    changed = driver(store, owner.subject_ref)
    assert store.confirm(held.reservation_id, changed.authority_ref).state == "CONFIRMED"


def test_new_hold_sweeps_the_same_requests_expired_hold_on_another_trip(store):
    owner, offer = bookable(store)
    alternative = trip(store, owner)
    store.set_inventory(alternative.trip_id, 1, 0, owner.authority_ref)
    _, request = proposed(store, offer)
    held = store.hold(offer.trip_id, request.request_id, 1, "hold")
    with psycopg.connect(store.dsn) as conn:
        conn.execute(
            """UPDATE booking.reservations SET created_at = now() - interval '11 minutes',
                expires_at = now() - interval '1 minute' WHERE reservation_id = %s""",
            (held.reservation_id,),
        )
    replacement = store.hold(alternative.trip_id, request.request_id, 1, "alternate-hold")
    assert replacement.state == "HELD"
    assert store.get_reservation(held.reservation_id).state == "EXPIRED"


def test_replayed_consent_cannot_restore_an_erased_passenger(store):
    account, consent = uuid4().hex, uuid4().hex
    person = store.grant_passenger(account, consent)
    assert store.grant_passenger(account, consent) == person
    store.erase_passenger(person.authority_ref)
    with pytest.raises(BookingError, match="consent"):
        store.grant_passenger(account, consent)
    assert store.grant_passenger(account, uuid4().hex).authority_ref != person.authority_ref


def test_private_cli_demo_persists_a_confirmed_booking(database):
    env = {**os.environ, "BOOKING_DSN": database, "SAFARHUB_ENV": "test"}

    def cli(command, *, environment=env):
        return subprocess.run(
            [sys.executable, "-m", "safarhub_booking", command],
            env=environment, capture_output=True, text=True, timeout=15,
        )

    assert cli("migrate").returncode == 0
    launched = cli("demo")
    assert launched.returncode == 0, launched.stderr
    demo = json.loads(launched.stdout)
    assert demo["states"] == ["REQUESTED", "PROPOSED", "HELD", "CONFIRMED"]
    assert [event["type"] for event in demo["notifications"]] == [
        "reservation.held.v1", "reservation.confirmed.v1",
    ]
    assert BookingStore(database).get_reservation(demo["reservation_id"]).state == "CONFIRMED"
    denied = cli("demo", environment={**env, "SAFARHUB_ENV": "prod"})
    assert denied.returncode == 2
    assert "dev or test" in denied.stderr


def test_erasure_covers_bookings_and_contact_references_from_older_passenger_authorities(store):
    _, offer = bookable(store, capacity=2)
    account = uuid4().hex
    first = store.grant_passenger(account, uuid4().hex)
    window = RequestInput(
        offer.origin, offer.destination, offer.departure_at, offer.departure_at, 1,
    )
    first_request = store.create_request(window, first.authority_ref, "older-consent-request")
    store.propose(first_request.request_id)
    hold = store.hold(offer.trip_id, first_request.request_id, 1, "hold")
    store.revoke_authority(first.authority_ref)
    current = store.grant_passenger(account, uuid4().hex)
    second_request = store.create_request(window, current.authority_ref, "new-consent-request")

    assert store.erase_passenger(current.authority_ref) == 2
    assert store.get_request(first_request.request_id).state == "ERASED"
    assert store.get_request(second_request.request_id).state == "ERASED"
    assert store.get_reservation(hold.reservation_id).state == "CANCELLED"
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute(
            "SELECT authority_ref FROM booking.authorities WHERE account_ref = %s", (account,),
        ).fetchall() == []


def test_admin_verified_no_show_is_versioned_without_fulfilling_the_booking(store):
    owner, offer = bookable(store)
    person, request = proposed(store, offer)
    held = store.hold(offer.trip_id, request.request_id, 1, "hold")
    store.confirm(held.reservation_id, owner.authority_ref)
    store.confirm(held.reservation_id, person.authority_ref)
    admin = store.grant_admin(uuid4().hex)
    evidence = uuid4().hex
    with pytest.raises(BookingError, match="after departure"):
        store.verify_execution_evidence(offer.trip_id, held.reservation_id, "NO_SHOW", admin.authority_ref, evidence)
    release_departure_and_listing(store, offer)
    assert store.verify_execution_evidence(
        offer.trip_id, held.reservation_id, "NO_SHOW", admin.authority_ref, evidence,
    )
    with pytest.raises(BookingError, match="version"):
        store.record_execution(offer.trip_id, "NO_SHOW", admin.authority_ref, evidence, 1)
    receipt = store.record_execution(offer.trip_id, "NO_SHOW", admin.authority_ref, evidence, 0)
    assert receipt.outcome == "NO_SHOW"
    assert store.get_request(request.request_id).state == "NO_SHOW"


def test_admin_snapshot_and_support_dispute_use_live_booking_versions(store):
    owner, offer = bookable(store)
    passenger, request = proposed(store, offer)
    held = store.hold(offer.trip_id, request.request_id, 1, "hold")
    store.confirm(held.reservation_id, passenger.authority_ref)
    confirmed = store.confirm(held.reservation_id, owner.authority_ref)
    legacy_actor = "+998901234567@example.com"
    legacy_target = str(uuid4())
    with psycopg.connect(store.dsn) as conn:
        conn.execute("""INSERT INTO booking.admin_action_audit
            (audit_id,actor_ref,action,target_ref,expected_version,new_version,reason_code)
            VALUES (%s,%s,'DISPUTE_OPENED',%s,1,1,'OUTCOME')""",
            (uuid4(), legacy_actor, legacy_target))
    snapshot = store.admin_snapshot()
    legacy_action = next(item for item in snapshot["admin_actions"]
                         if item["target_ref"] == legacy_target)
    assert legacy_action["actor_ref"].startswith("booking:actor:v1:")
    assert legacy_actor not in repr(snapshot)
    row = next(item for item in snapshot["bookings"] if item["reservation_id"] == confirmed.reservation_id)
    assert row["state"] == "CONFIRMED"
    assert row["driver_accepted"] and row["passenger_accepted"]
    key = str(uuid4())
    dispute = store.admin_open_dispute(confirmed.reservation_id, actor="support-operator",
                                       expected_version=confirmed.version, reason="OUTCOME",
                                       idempotency_key=key)
    assert dispute.reservation_id == confirmed.reservation_id
    with psycopg.connect(store.dsn) as conn:
        conn.execute("UPDATE booking.reservations SET version=version+1 WHERE reservation_id=%s",
                     (confirmed.reservation_id,))
    replay = store.admin_open_dispute(confirmed.reservation_id, actor="support-operator",
                                      expected_version=confirmed.version, reason="OUTCOME",
                                      idempotency_key=key)
    assert replay == dispute
    audit_snapshot = store.admin_snapshot(reservation_id=confirmed.reservation_id)["admin_actions"]
    assert len(audit_snapshot) == 1 and audit_snapshot[0]["action"] == "DISPUTE_OPENED"
    assert audit_snapshot[0]["target_ref"] == str(confirmed.reservation_id)
    with pytest.raises(BookingError, match="Idempotency"):
        store.admin_open_dispute(confirmed.reservation_id, actor="support-operator",
                                 expected_version=confirmed.version, reason="NO_SHOW", idempotency_key=key)
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT action,expected_version,new_version FROM booking.admin_action_audit "
                            "WHERE target_ref=%s", (str(confirmed.reservation_id),)).fetchone() == (
            "DISPUTE_OPENED", confirmed.version, confirmed.version,
        )
        assert conn.execute("SELECT count(*) FROM booking.admin_action_audit WHERE target_ref=%s",
                            (str(confirmed.reservation_id),)).fetchone()[0] == 1
    with pytest.raises(BookingError, match="version"):
        store.admin_open_dispute(confirmed.reservation_id, actor="support-operator",
                                 expected_version=confirmed.version - 1, reason="OUTCOME",
                                 idempotency_key=str(uuid4()))


def test_driver_proof_review_is_staged_without_issuing_authority(store):
    challenge_id, driver_ref, account_ref, review_ref = uuid4(), uuid4().hex, uuid4().hex, uuid4().hex
    store.stage_driver_challenge(challenge_id, driver_ref, account_ref, review_ref,
                                 datetime.now(UTC) + timedelta(minutes=10))
    challenge = next(row for row in store.admin_snapshot()["driver_challenges"]
                     if row["challenge_id"] == challenge_id)
    assert not challenge["verified"] and not challenge["proof_reviewed"]
    with pytest.raises(BookingError, match="approved"):
        store.verify_driver(challenge_id, account_ref, review_ref)
    result = store.admin_review_driver_challenge(challenge_id, actor="support-operator",
                                                 expected_revision=challenge["revision"],
                                                 reason_code="driver_proof_review", decision="APPROVE")
    assert result["status"] == "REVIEWED_APPROVE"
    reviewed = next(row for row in store.admin_snapshot()["driver_challenges"]
                    if row["challenge_id"] == challenge_id)
    assert reviewed["proof_reviewed"] and not reviewed["verified"]
    assert store.verify_driver(challenge_id, account_ref, review_ref).role == "DRIVER"
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT action FROM booking.admin_action_audit").fetchone()[0] == "DRIVER_PROOF_REVIEWED"


def test_rejected_staged_driver_proof_never_issues_authority(store):
    challenge, driver_ref, account, proof = uuid4(), uuid4().hex, uuid4().hex, uuid4().hex
    store.stage_driver_challenge(challenge, driver_ref, account, proof, datetime.now(UTC) + timedelta(minutes=10))
    row = next(item for item in store.admin_snapshot()["driver_challenges"] if item["challenge_id"] == challenge)
    result = store.admin_review_driver_challenge(challenge, actor="reviewer", expected_revision=row["revision"],
                                                 reason_code="proof_rejected", decision="REJECT")
    assert result["status"] == "REVIEWED_REJECT"
    with pytest.raises(BookingError, match="approved"):
        store.verify_driver(challenge, account, proof)


def test_driver_review_cannot_mutate_legacy_approval_and_exact_retry_is_audited_once(store):
    from datetime import timedelta

    legacy, driver, account, proof = uuid4(), uuid4().hex, uuid4().hex, uuid4().hex
    store.approve_driver_challenge(legacy, driver, account, proof, datetime.now(UTC) + timedelta(minutes=10))
    legacy_row = next(row for row in store.admin_snapshot()["driver_challenges"]
                      if row["challenge_id"] == legacy)
    with pytest.raises(BookingError, match="pending challenge"):
        store.admin_review_driver_challenge(legacy, actor="operator",
                                            expected_revision=legacy_row["revision"],
                                            reason_code="review_legacy", decision="REJECT")
    assert store.verify_driver(legacy, account, proof).role == "DRIVER"

    staged, staged_driver, staged_account, staged_proof = (
        uuid4(), uuid4().hex, uuid4().hex, uuid4().hex,
    )
    store.stage_driver_challenge(staged, staged_driver, staged_account, staged_proof,
                                 datetime.now(UTC) + timedelta(minutes=10))
    staged_row = next(row for row in store.admin_snapshot()["driver_challenges"]
                      if row["challenge_id"] == staged)
    reviewed = store.admin_review_driver_challenge(staged, actor="operator",
                                                   expected_revision=staged_row["revision"],
                                                   reason_code="review_proof", decision="APPROVE")
    store.verify_driver(staged, staged_account, staged_proof)
    retry = store.admin_review_driver_challenge(staged, actor="operator",
                                                expected_revision=staged_row["revision"],
                                                reason_code="review_proof", decision="APPROVE")
    assert reviewed["replayed"] is False and retry["replayed"] is True
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM booking.admin_action_audit "
                            "WHERE action='DRIVER_PROOF_REVIEWED' AND target_ref=%s",
                            (str(staged),)).fetchone()[0] == 1


def test_trusted_driver_proof_staging_helper_creates_pending_challenge(store):
    from safarhub_booking.__main__ import stage_driver_proof

    challenge = stage_driver_proof(store, driver_ref=f"subject:{uuid4()}",
                                   account_ref=f"account:{uuid4()}", proof_ref=f"proof:{uuid4()}",
                                   expires_in=300)
    item = next(row for row in store.admin_snapshot()["driver_challenges"]
                if row["challenge_id"] == challenge)
    assert item["review_state"] == "PENDING" and not item["verified"]


def test_driver_review_exact_retry_survives_later_challenge_high_water_advance(store):
    first, second = uuid4(), uuid4()
    driver = f"subject:{uuid4()}"
    account_a, proof_a = f"account:{uuid4()}", f"proof:{uuid4()}"
    account_b, proof_b = f"account:{uuid4()}", f"proof:{uuid4()}"
    expires = datetime.now(UTC) + timedelta(minutes=10)
    store.stage_driver_challenge(first, driver, account_a, proof_a, expires)
    first_row = next(row for row in store.admin_snapshot()["driver_challenges"]
                     if row["challenge_id"] == first)
    accepted = store.admin_review_driver_challenge(first, actor="operator",
                                                  expected_revision=first_row["revision"],
                                                  reason_code="review_first", decision="APPROVE")
    store.stage_driver_challenge(second, driver, account_b, proof_b, expires)
    retry = store.admin_review_driver_challenge(first, actor="operator",
                                                expected_revision=first_row["revision"],
                                                reason_code="review_first", decision="APPROVE")
    assert accepted["replayed"] is False and retry["replayed"] is True
    second_row = next(row for row in store.admin_snapshot()["driver_challenges"]
                      if row["challenge_id"] == second)
    assert second_row["review_state"] == "PENDING" and not second_row["verified"]


def test_driver_review_requires_separate_capability(monkeypatch):
    from safarhub_booking import admin_api
    from safarhub_contracts.internal_http import ServiceError

    support = {"environment": "test", "principal": "support", "grants": [
        {"role": "BOOKING_SUPPORT", "environment": "test", "scope_type": "global", "scope_id": "*"},
    ]}
    monkeypatch.setattr(admin_api, "_authorized", lambda *_: support)
    payload = {"action": "review_driver", "challenge_id": str(uuid4()), "expected_revision": 1,
               "if_match": '"1"', "reason_code": "proof_review", "decision": "APPROVE"}
    class Store:
        def admin_review_driver_challenge(self, *_args, **_kwargs):
            return {"status": "REVIEWED_APPROVE"}
    with pytest.raises(ServiceError) as denied:
        admin_api.dispatch("/admin/booking", payload, "unused", store=Store())
    assert denied.value.status == 403
    support["grants"].append({"role": "BOOKING_SUPPORT", "environment": "test",
                              "scope_type": "service", "scope_id": "booking.driver_review"})
    result = admin_api.dispatch("/admin/booking", payload, "unused", store=Store())
    assert result["status"] == "REVIEWED_APPROVE"


def test_booking_audit_owner_requires_current_auditor_service_scope(monkeypatch):
    from safarhub_booking import admin_api
    from safarhub_contracts.internal_http import ServiceError

    claims = {"environment": "test", "principal": "auditor", "grants": [
        {"role": "AUDITOR", "environment": "test", "scope_type": "service", "scope_id": "booking"},
    ]}
    def authorized(_path, payload, _header):
        if payload.get("action") == "audit" and not admin_api._has_audit_scope(claims):
            raise ServiceError(403, "scope")
        return claims

    monkeypatch.setattr(admin_api, "_authorized", authorized)

    class Store:
        def admin_audit_snapshot(self, *, limit):
            assert limit == 1
            return [{"action": "DISPUTE_OPENED", "target_ref": "opaque-target", "reason_code": "OUTCOME"}]

    result = admin_api.dispatch("/admin/booking", {"action": "audit", "limit": 1}, "signed", store=Store())
    assert result["actions"][0]["action"] == "DISPUTE_OPENED"
    assert "reason" not in result["actions"][0]
    claims["grants"] = [{"role": "AUDITOR", "environment": "test",
                         "scope_type": "service", "scope_id": "raw"}]
    with pytest.raises(ServiceError) as denied:
        admin_api.dispatch("/admin/booking", {"action": "audit"}, "signed", store=Store())
    assert denied.value.status == 403


def test_booking_admin_audit_retention_is_configured_bounded_and_old_rows_only(store):
    old_targets = [str(uuid4()), str(uuid4())]
    recent_target = str(uuid4())
    with psycopg.connect(store.dsn) as conn:
        for target in old_targets:
            conn.execute("""INSERT INTO booking.admin_action_audit
                (audit_id,actor_ref,action,target_ref,expected_version,new_version,reason_code,occurred_at)
                VALUES (%s,'retention-test','DISPUTE_OPENED',%s,1,1,'OUTCOME',now()-interval '60 days')""",
                (uuid4(), target))
        conn.execute("""INSERT INTO booking.admin_action_audit
            (audit_id,actor_ref,action,target_ref,expected_version,new_version,reason_code)
            VALUES (%s,'retention-test','DISPUTE_OPENED',%s,1,1,'OUTCOME')""",
            (uuid4(), recent_target))

    with pytest.raises(BookingError, match="retention"):
        store.prune_admin_action_audit(retention_days=29, batch_size=1)
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        with store.transaction() as conn:
            conn.execute("SELECT booking.prune_admin_action_audit(30,NULL)")
    assert store.prune_admin_action_audit(retention_days=30, batch_size=1) == 1
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM booking.admin_action_audit WHERE target_ref=ANY(%s)",
                            (old_targets,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM booking.admin_action_audit WHERE target_ref=%s",
                            (recent_target,)).fetchone()[0] == 1


def test_dispute_owner_route_maps_if_match_stale_and_idempotency_conflict(store, monkeypatch):
    from safarhub_booking import admin_api
    from safarhub_contracts.internal_http import ServiceError
    monkeypatch.setattr(admin_api, "_authorized", lambda *_: {
        "environment": "test", "principal": "support", "grants": [
            {"role": "BOOKING_SUPPORT", "environment": "test", "scope_type": "global", "scope_id": "*"},
        ],
    })
    owner, offer = bookable(store)
    passenger, request = proposed(store, offer)
    held = store.hold(offer.trip_id, request.request_id, 1, "admin-route-hold")
    store.confirm(held.reservation_id, passenger.authority_ref)
    confirmed = store.confirm(held.reservation_id, owner.authority_ref)
    base = {"action": "dispute", "reservation_id": str(confirmed.reservation_id),
            "expected_version": confirmed.version, "reason_code": "OUTCOME", "idempotency_key": "owner-case"}
    with pytest.raises(ServiceError) as stale_header:
        admin_api.dispatch("/admin/booking", {**base, "if_match": '"999"'}, "unused", store=store)
    assert stale_header.value.status == 412
    with pytest.raises(ServiceError) as stale_version:
        admin_api.dispatch("/admin/booking", {**base, "expected_version": confirmed.version - 1,
                                                "if_match": f'"{confirmed.version - 1}"'}, "unused", store=store)
    assert stale_version.value.status == 412
    result = admin_api.dispatch("/admin/booking", {**base, "if_match": f'"{confirmed.version}"'},
                                "unused", store=store)
    with pytest.raises(ServiceError) as conflict:
        admin_api.dispatch("/admin/booking", {**base, "reason_code": "NO_SHOW",
                                                "if_match": f'"{confirmed.version}"'}, "unused", store=store)
    assert result["dispute_id"] and conflict.value.status == 409


def test_migration_and_application_use_separate_roles(database):
    migrator = f"booking_migrator_{uuid4().hex}"
    app_role = f"booking_app_{uuid4().hex}"
    migration_role, application_role = map(sql.Identifier, (migrator, app_role))
    with psycopg.connect(database, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {}").format(migration_role))
        admin.execute(sql.SQL("CREATE ROLE {}").format(application_role))
        admin.execute(sql.SQL("CREATE SCHEMA booking AUTHORIZATION {}").format(migration_role))
        try:
            migrator_dsn = make_conninfo(database, options=f"-c role={migrator}")
            BookingStore.migrate(migrator_dsn, app_role=app_role)
            BookingStore.migrate(migrator_dsn, app_role=app_role)
            app_dsn = make_conninfo(database, options=f"-c role={app_role}")
            with psycopg.connect(app_dsn) as app:
                assert not app.execute(
                    "SELECT has_schema_privilege(current_user, 'booking', 'CREATE')",
                ).fetchone()[0]
                assert not app.execute(
                    "SELECT has_table_privilege(current_user, 'booking.alembic_version', 'SELECT')",
                ).fetchone()[0]
                assert not app.execute(
                    "SELECT has_table_privilege(current_user, 'booking.admin_action_audit', 'DELETE')",
                ).fetchone()[0]
                assert not app.execute(
                    "SELECT has_table_privilege(current_user, 'booking.admin_action_audit', 'UPDATE')",
                ).fetchone()[0]
                assert app.execute(
                    "SELECT has_table_privilege(current_user, 'booking.admin_action_audit', 'INSERT')",
                ).fetchone()[0]
                assert app.execute(
                    "SELECT has_table_privilege(current_user, 'booking.admin_action_audit', 'SELECT')",
                ).fetchone()[0]
                assert app.execute("""SELECT has_function_privilege(current_user,
                    'booking.prune_admin_action_audit(integer,integer)', 'EXECUTE')""").fetchone()[0]
                with pytest.raises(psycopg.errors.InvalidParameterValue):
                    with app.transaction():
                        app.execute("SELECT booking.prune_admin_action_audit(30,NULL)")
                audit_id, target = uuid4(), uuid4().hex
                contact_actor = "+998901234567@example.com"
                app.execute("""INSERT INTO booking.admin_action_audit
                    (audit_id,actor_ref,action,target_ref,expected_version,new_version,reason_code,occurred_at)
                    VALUES (%s,%s,'DISPUTE_OPENED',%s,1,2,'OUTCOME',now()-interval '60 days')""",
                    (audit_id, contact_actor, target))
                assert app.execute("SELECT actor_ref FROM booking.admin_action_audit WHERE audit_id=%s",
                                   (audit_id,)).fetchone() == (contact_actor,)
            for statement in (
                "UPDATE booking.admin_action_audit SET actor_ref='forged' WHERE audit_id=%s",
                "DELETE FROM booking.admin_action_audit WHERE audit_id=%s",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with psycopg.connect(app_dsn) as app:
                        app.execute(statement, (audit_id,))
            app_store = BookingStore(app_dsn)
            projected = app_store.admin_audit_snapshot(limit=200)
            assert any(row["actor_ref"].startswith("booking:actor:v1:") for row in projected)
            assert contact_actor not in repr(projected)
            assert app_store.prune_admin_action_audit(retention_days=30, batch_size=1) == 1
            with psycopg.connect(app_dsn) as app:
                assert app.execute("SELECT count(*) FROM booking.admin_action_audit WHERE audit_id=%s",
                                   (audit_id,)).fetchone()[0] == 0
            owner, offer = bookable(BookingStore(app_dsn))
            assert owner.subject_ref == offer.driver_ref
        finally:
            admin.execute(sql.SQL("DROP OWNED BY {}, {}").format(migration_role, application_role))
            admin.execute(sql.SQL("DROP ROLE {}, {}").format(migration_role, application_role))
