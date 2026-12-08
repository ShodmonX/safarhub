# SafarHub booking

Booking owns PostgreSQL schema `booking`. The Python boundary is
`safarhub_booking.BookingStore`. It accepts stable trip and place IDs, reviewed
identity evidence and opaque account references from authenticated internal
adapters. Keep the adapter's credentials and authority references private.
Only trusted identity, consent, support and trip adapters may issue grants,
approve challenges, project trip data or request erasure.

For local synthetic review, `python -m safarhub_booking stage-driver-proof-demo`
creates an opaque pending challenge and prints only its challenge ID. A trusted
operator with the separate `BOOKING_SUPPORT` service grant
`booking.driver_review` can then review it in the admin panel. The explicit
`stage-driver-proof --driver-ref REF --account-ref REF --proof-ref REF`
command accepts only caller-supplied opaque references and is restricted to
`dev` and `test`; there is no browser endpoint for staging proof.

## Container commands

Run `python -m safarhub_booking migrate` with the migrator's database credentials.
Run `python -m safarhub_booking demo` with the application credentials and
`SAFARHUB_ENV=dev` or `SAFARHUB_ENV=test`. From the workspace root,
`make booking-demo` prepares the services and runs the demo. It persists a synthetic request,
match, hold and bilateral confirmation. Its notification callback consumes
only messages for the synthetic reservation. It emits one JSON object with
the reservation ID, state sequence and synthetic notification receipts.

Run `python -m safarhub_booking expire-holds` periodically under the
application role. Each invocation expires due holds in up to 100 trips and
prints the number of transitions. New holds and confirmation also evaluate
the deadline in the seat transaction.

Schedule `python -m safarhub_booking prune-admin-audit` under the application
role to retain only recent booking support audit rows. Each run removes at
most 1000 rows older than `BOOKING_ADMIN_AUDIT_RETENTION_DAYS` (default 365,
bounded to 30–3650 days). `BOOKING_ADMIN_AUDIT_RETENTION_BATCH` can lower the
per-run limit (1–1000). The application role can call only this bounded
retention function; it cannot directly delete audit rows.

| Setting | Purpose |
| --- | --- |
| `BOOKING_DSN_FILE` | Mounted file containing a PostgreSQL connection string |
| `BOOKING_DSN` | Connection string supplied by the runner |
| `BOOKING_DB_USER`, `BOOKING_DB_PASSWORD_FILE` | Compose account and mounted password file when a DSN is absent |
| `BOOKING_DB_HOST`, `BOOKING_DB_NAME` | Optional Compose database address and name, defaulting to `postgres` and `safarhub` |
| `BOOKING_DB_APP_ROLE` | Optional app role to grant booking DML and schema usage during migration |

The migrator must own the pre-created `booking` schema. For a new local
database it can create the schema when it has database-level CREATE. Keep
the application role separate. Migration tracking in
`booking.alembic_version` is protected from the application role.

## Command sequences

- Project a matching-eligible canonical trip using `register_trip(TripOffer(...))`.
  Place references must be canonical and the endpoint order verified. The
  offer records a verified departure instant and listing expiry. A stale trip
  projection leaves the latest owner snapshot in effect.
- Approve a reviewed driver challenge, then exchange its challenge, reviewed
  account and review reference with `verify_driver`. Inventory starts at
  version zero. Only the current authority for the trip's driver can call
  `set_inventory`. Seat counts supplied by adverts do not enter allocation.
- Grant a passenger with a fresh, opaque consent reference, call
  `create_request`, then `propose` and `hold`. A hold covers the full
  party for ten minutes. The two participants separately call `confirm`
  with their current authorities. The second acceptance and confirmation
  event commit in the same transaction.
- Cancel an active booking using `cancel`. The audit and transition are
  durable and carry no refund obligation. Participants or support can use
  `open_dispute` to record a reason code.
- After departure, a verified admin or both participants can call
  `verify_execution_evidence` for a common opaque evidence reference.
  Call `record_execution` with that reference and the trip's expected
  execution version, starting at zero. The evidence protects the specific
  reservation and outcome. Listing expiry does not supply execution evidence.
- Process a verified passenger erasure through `erase_passenger`. Booking
  clears request inputs, account and consent references across that
  account's booking grants, suppresses pending messages and releases active
  seats. Minimal audit and a one-way consent replay marker are retained.

`deliver_notification(send)` is a bounded-retry outbox adapter. The callback
should return only after durable downstream acknowledgement and deduplicate
by `Notification.event_id`. An interrupted delivery can be attempted again
with the same ID. The event includes the reservation version for consumers
that receive notifications out of sequence. Deployment-specific routing and
private recipient lookup belong to the delivery adapter.

## Docker verification

From the workspace root with the Compose PostgreSQL service running:

```sh
docker compose run --rm --no-deps tools python -m pytest -q -p no:cacheprovider ta-booking/tests
```

The tests create disposable databases using the Compose PostgreSQL admin
secret. An alternative disposable cluster can be configured using
`BOOKING_TEST_ADMIN_DSN`.
