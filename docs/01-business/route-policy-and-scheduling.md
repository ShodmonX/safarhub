# Dynamic Route Policy & Scheduling Engine

## Core design
Geography consists of `Place`, `PlaceAlias`, `RouteTemplate`, `RouteSegment`, `RoutePolicy`, `SourceDefaultContext` — no named place is built into code. Policy lookup may be **MISSING**. The system still creates trip and, in MVP PERMISSIVE, publishes it if other blockers are absent.

## Policy definition (suggested)
```json
{
  "route_key": {"origin_place_id": "uuid", "destination_place_id": "uuid"},
  "estimated_duration_min": null,
  "estimated_duration_max": null,
  "turnaround_buffer_minutes": null,
  "reposition_policy": "ROUTE_LOOKUP",
  "effective_from": "2026-11-18T00:00:00Z",
  "effective_to": null,
  "revision": 1,
  "enforcement_mode": "PERMISSIVE",
  "provenance": "ADMIN_CONFIGURED"
}
```
Duration nullable: `null` means unknown. Direction may be asymmetric: `A→B` and `B→A` can have different policy. Multi-stop routes use segment accumulation only when stop order verified; otherwise assessment unknown.

## Feasibility inequality
For confirmed same driver, two independent trip plans A, B:

`earliest_start_B = departure_A + duration_A(max trusted bound) + turnaround_A + reposition(end_A, start_B)`

`INFEASIBLE` iff all valid candidate timings require `start_B < earliest_start_B`, using reliable route bounds, identity and trip differentiation. Else `FEASIBLE` when sufficient evidence positively permits; else `INDETERMINATE`.

The above is a **conservative policy rule**, not real-world GPS proof; if duration distributions/road hazards uncertain use configurable ranges and confidence. Do not infer a 2h round-trip by hardcoded path names.

## Missing route policy
- Raw + candidate persisted; trip created even if policy missing.
- `assessment = INDETERMINATE; reason = ROUTE_POLICY_MISSING`.
- Outbox `policy.route_config_requested.v1` once per normalized direction/source scope and policy type; admin offline safe.
- Under MVP `PERMISSIVE`, this reason does **not** block publication; still apply identity, safety, moderation and definitive collisions.
- `STRICT` optional future policy: candidate persisted; canonical trip may remain pending admission depending explicit product rollout; public publication held, never silently thrown away.
- Admin sets policy -> publishes `policy.route_updated.v1`; re-evaluate impacted *active* trips, including conflicts and visibility; replay window bounded/audited.
- If route name unresolved, create location-resolution admin task, not fictitious `Place` with random coordinates.

## Other checks
- Independent drivers same path/time are not conflicts.
- Multiple adverts of same trip are merge/update candidates; no schedule collision until independent-trip decision.
- Vehicle or staff sharing optional future constraint, not automatically inferred from phone.
- Tight turnaround with exact times and confirmed route durations can be conflict; policy incomplete -> indeterminate.
- Timestamps across midnight use absolute UTC plus local display; no calendar-day trip quotas.

## Policy change concurrency
Every assessment key: `driver_id + sorted trip_ids + policy_revision + identity_revision + time_resolution_revision`; replace only with compare-and-swap, re-evaluation idempotent. Publication read model updates only from monotonic aggregate versions. Admin decisions anchor case and evidence version.

## Failure policy
Route service unavailable -> use last known **versioned** safe cache or mark indeterminate. Do not block MVP publication solely for missing route config. Suspicion/authorization checks fail closed independently. Queue tasks are idempotent; admin is not in synchronous request path.
