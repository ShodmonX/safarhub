from alembic import op


revision = "0001_booking"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE booking.driver_subjects (
            subject_ref text PRIMARY KEY,
            challenge_revision integer NOT NULL DEFAULT 0
        );
        CREATE TABLE booking.authorities (
            authority_ref uuid PRIMARY KEY,
            subject_ref text NOT NULL,
            role text NOT NULL CHECK (role IN ('DRIVER', 'PASSENGER', 'ADMIN')),
            account_ref text,
            consent_ref text,
            consent_fingerprint bytea UNIQUE,
            revoked_at timestamptz,
            erased_at timestamptz,
            CHECK (account_ref IS NOT NULL OR erased_at IS NOT NULL)
        );
        CREATE UNIQUE INDEX booking_active_role_account ON booking.authorities (role, account_ref)
            WHERE revoked_at IS NULL;
        CREATE UNIQUE INDEX booking_active_driver_subject ON booking.authorities (subject_ref)
            WHERE role = 'DRIVER' AND revoked_at IS NULL;
        CREATE TABLE booking.driver_challenges (
            challenge_id uuid PRIMARY KEY,
            subject_ref text NOT NULL REFERENCES booking.driver_subjects,
            account_ref text NOT NULL,
            review_ref text NOT NULL UNIQUE,
            revision integer NOT NULL,
            expires_at timestamptz NOT NULL,
            authority_ref uuid REFERENCES booking.authorities
        );
        CREATE TABLE booking.trips (
            trip_id uuid PRIMARY KEY,
            driver_ref text NOT NULL,
            origin text NOT NULL,
            destination text NOT NULL CHECK (origin <> destination),
            departure_at timestamptz NOT NULL,
            listing_expires_at timestamptz NOT NULL CHECK (listing_expires_at <= departure_at),
            verified_endpoint_order boolean NOT NULL,
            advertised_seats integer CHECK (advertised_seats >= 0),
            source_version integer NOT NULL CHECK (source_version > 0),
            execution_version integer NOT NULL DEFAULT 0 CHECK (execution_version >= 0)
        );
        CREATE INDEX booking_trip_match ON booking.trips (origin, destination, departure_at)
            WHERE verified_endpoint_order;
        CREATE TABLE booking.inventory (
            trip_id uuid PRIMARY KEY REFERENCES booking.trips,
            capacity integer NOT NULL CHECK (capacity >= 0),
            version integer NOT NULL CHECK (version > 0)
        );
        CREATE TABLE booking.inventory_commands (
            trip_id uuid NOT NULL REFERENCES booking.trips,
            expected_version integer NOT NULL,
            authority_ref uuid NOT NULL REFERENCES booking.authorities,
            capacity integer NOT NULL CHECK (capacity >= 0),
            PRIMARY KEY (trip_id, expected_version)
        );
        CREATE TABLE booking.requests (
            request_id uuid PRIMARY KEY,
            passenger_authority uuid REFERENCES booking.authorities,
            idempotency_key text,
            origin text,
            destination text,
            window_from timestamptz,
            window_to timestamptz,
            count integer NOT NULL CHECK (count > 0),
            erased_at timestamptz,
            UNIQUE (passenger_authority, idempotency_key),
            CHECK (
                (erased_at IS NULL AND passenger_authority IS NOT NULL
                    AND idempotency_key IS NOT NULL AND origin IS NOT NULL AND destination IS NOT NULL
                    AND origin <> destination AND window_from IS NOT NULL AND window_to IS NOT NULL
                    AND window_from <= window_to)
                OR
                (erased_at IS NOT NULL AND passenger_authority IS NULL
                    AND idempotency_key IS NULL AND origin IS NULL AND destination IS NULL
                    AND window_from IS NULL AND window_to IS NULL)
            )
        );
        CREATE TABLE booking.proposals (
            request_id uuid NOT NULL REFERENCES booking.requests,
            trip_id uuid NOT NULL REFERENCES booking.trips,
            PRIMARY KEY (request_id, trip_id)
        );
        CREATE TABLE booking.reservations (
            reservation_id uuid PRIMARY KEY,
            trip_id uuid NOT NULL REFERENCES booking.trips,
            request_id uuid NOT NULL REFERENCES booking.requests,
            idempotency_key text,
            count integer NOT NULL CHECK (count > 0),
            state text NOT NULL CHECK (state IN (
                'HELD', 'CONFIRMED', 'EXPIRED', 'CANCELLED', 'FULFILLED', 'NO_SHOW'
            )),
            version integer NOT NULL CHECK (version > 0),
            created_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL CHECK (expires_at = created_at + interval '10 minutes'),
            driver_accepted boolean NOT NULL DEFAULT false,
            passenger_accepted boolean NOT NULL DEFAULT false,
            UNIQUE (request_id, idempotency_key),
            UNIQUE (trip_id, reservation_id),
            CHECK (
                state NOT IN ('CONFIRMED', 'FULFILLED', 'NO_SHOW')
                OR (driver_accepted AND passenger_accepted)
            )
        );
        CREATE UNIQUE INDEX booking_one_active_reservation ON booking.reservations (request_id)
            WHERE state IN ('HELD', 'CONFIRMED', 'FULFILLED', 'NO_SHOW');
        CREATE INDEX booking_reservation_trip ON booking.reservations (trip_id);
        CREATE INDEX booking_reservation_due ON booking.reservations (expires_at, trip_id)
            WHERE state = 'HELD';
        CREATE TABLE booking.cancellations (
            reservation_id uuid PRIMARY KEY REFERENCES booking.reservations,
            actor_role text NOT NULL,
            reason text NOT NULL CHECK (reason IN ('ACTOR', 'ERASURE', 'EXECUTION')),
            idempotency_key text,
            refund_required boolean NOT NULL DEFAULT false CHECK (NOT refund_required),
            cancelled_at timestamptz NOT NULL
        );
        CREATE TABLE booking.execution_evidence (
            evidence_id uuid PRIMARY KEY,
            evidence_ref text UNIQUE,
            trip_id uuid NOT NULL,
            reservation_id uuid NOT NULL,
            outcome text NOT NULL CHECK (outcome IN ('FULFILLED', 'NO_SHOW', 'CANCELLED')),
            driver_attested boolean NOT NULL DEFAULT false,
            passenger_attested boolean NOT NULL DEFAULT false,
            admin_verified boolean NOT NULL DEFAULT false,
            FOREIGN KEY (trip_id, reservation_id)
                REFERENCES booking.reservations (trip_id, reservation_id)
        );
        CREATE TABLE booking.execution_receipts (
            receipt_id uuid PRIMARY KEY,
            trip_id uuid NOT NULL REFERENCES booking.trips,
            reservation_id uuid UNIQUE NOT NULL REFERENCES booking.reservations,
            evidence_id uuid UNIQUE NOT NULL REFERENCES booking.execution_evidence,
            outcome text NOT NULL,
            version integer NOT NULL CHECK (version > 0),
            recorded_at timestamptz NOT NULL,
            UNIQUE (trip_id, version)
        );
        CREATE TABLE booking.disputes (
            dispute_id uuid PRIMARY KEY,
            reservation_id uuid NOT NULL REFERENCES booking.reservations,
            idempotency_key text,
            actor_role text NOT NULL,
            reason text NOT NULL CHECK (reason IN ('OUTCOME', 'CANCELLATION', 'NO_SHOW', 'OTHER')),
            opened_at timestamptz NOT NULL,
            UNIQUE (reservation_id, actor_role, idempotency_key)
        );
        CREATE TABLE booking.notification_outbox (
            event_id uuid PRIMARY KEY,
            event_type text NOT NULL,
            reservation_id uuid NOT NULL REFERENCES booking.reservations,
            aggregate_version integer NOT NULL CHECK (aggregate_version > 0),
            occurred_at timestamptz NOT NULL,
            payload jsonb NOT NULL,
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            delivered_at timestamptz,
            failed_at timestamptz,
            UNIQUE (event_type, reservation_id, aggregate_version)
        );
        CREATE INDEX booking_notification_pending ON booking.notification_outbox (next_attempt_at)
            WHERE delivered_at IS NULL AND failed_at IS NULL;
    """)
