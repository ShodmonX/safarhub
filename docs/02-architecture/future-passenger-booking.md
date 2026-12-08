# Future Passenger Requests, Reservation & Matching Extension

**Not in current MVP.** Designed to avoid abandoning present Trip/Identity/Time model.

## New bounded contexts
`PassengerIdentity`, `PassengerRequest`, `MatchProposal`, `SeatInventory`, `Reservation`, `PickupStop`, `TripExecutionEvidence`, `Notification`. They subscribe to stable `trip.*` and `listing.*` events; they do not edit raw Telegram observations.

## Reservation state machine (future)
```mermaid
stateDiagram-v2
  [*] --> REQUESTED
  REQUESTED --> PROPOSED: candidate matches
  PROPOSED --> HELD: capacity hold with TTL
  HELD --> CONFIRMED: driver and passenger accept
  HELD --> EXPIRED: TTL passes
  PROPOSED --> REJECTED
  CONFIRMED --> CANCELLED
  CONFIRMED --> FULFILLED: verified execution
```

## Required later invariants
- `advertised_seats` not guaranteed seats; only confirmed `SeatInventory` authoritative.
- Seat reservation uses atomic CAS/unique active hold and idempotent request key, avoids double booking.
- Time precision affects match (PERIOD produces broad candidate, not guaranteed pickup instant).
- Multi-stop route must have verified stop order/capacity before specific segment booking.
- Separate data controller/consent for passenger contact and location data.
- Booking transition cannot convert expired advert into completed ride automatically.
- Need compensation saga for booking cancellation if driver response delayed.

## Future events
`passenger.request_created.v1`, `match.proposed.v1`, `reservation.held.v1`, `reservation.confirmed.v1`, `reservation.cancelled.v1`, `driver.trip_confirmed.v1`, `trip.execution_verified.v1`. Older services can ignore these safely.

## Migration-friendly IDs
Do not use Telegram message ID as trip PK. Stable UUID trip ID referenced by all later reservations; observations and contacts remain independent, and booking service owns its schema/roles.
