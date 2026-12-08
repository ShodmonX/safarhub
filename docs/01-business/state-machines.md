# State Machines — Canonical v0.4

## 1. Separate orthogonal state machines
**Do not** compress candidate/admission/operation/execution/publication/moderation into one `status` field. State changes are guarded by evidence and monotonic aggregate version.

### Ingestion/advertisement
```mermaid
stateDiagram-v2
  [*] --> RECEIVED: source authorized
  RECEIVED --> PERSISTED: raw stored
  PERSISTED --> PRE_DEDUPED: fingerprint checked
  PRE_DEDUPED --> EXTRACTED: parsing allowed
  PRE_DEDUPED --> OBSERVATION_LINKED: safe exact context reuse
  EXTRACTED --> INVALID: schema/relevance failed
  EXTRACTED --> CANDIDATE_READY: valid assertions
  INVALID --> REVIEW: repair needed
  REVIEW --> CANDIDATE_READY: correction
  CANDIDATE_READY --> OBSERVATION_LINKED: new/merge/update resolution
```

### Trip candidate admission
```mermaid
stateDiagram-v2
  [*] --> PROPOSED
  PROPOSED --> EVALUATING
  EVALUATING --> LINKED_NEW: unique new offer
  EVALUATING --> LINKED_EXISTING: repost/update
  EVALUATING --> NEEDS_REVIEW: ambiguous identity/merge
  EVALUATING --> POLICY_PENDING: strict mode only, policy missing
  NEEDS_REVIEW --> EVALUATING: admin decision/new evidence
  POLICY_PENDING --> EVALUATING: policy configured
  LINKED_NEW --> [*]
  LINKED_EXISTING --> [*]
```

### Trip offering/lifecycle
```mermaid
stateDiagram-v2
  [*] --> SCHEDULED: accepted offer
  SCHEDULED --> CANCELLED: trusted cancel
  SCHEDULED --> EXPIRED: listing expiry reached
  SCHEDULED --> DEPARTED: trusted departure evidence
  DEPARTED --> COMPLETED: trusted arrival evidence
  DEPARTED --> OUTCOME_UNKNOWN: timeout without evidence
  EXPIRED --> [*]
  CANCELLED --> [*]
  COMPLETED --> [*]
  OUTCOME_UNKNOWN --> COMPLETED: retrospective verified evidence
```

**Semantic correction:** `EXPIRED` is an *offering/listing* outcome; actual ride execution remains separate `execution_status=UNKNOWN|DEPARTED|COMPLETED|NOT_OCCURRED_CONFIRMED`. An expired listing may later get retrospective actual completion without becoming searchable again. The above diagram is an operator convenience view, not one SQL enum.

### Conflict case
```mermaid
stateDiagram-v2
  [*] --> DETECTED
  DETECTED --> UNDER_REVIEW: blocking problem
  UNDER_REVIEW --> RESOLVED: merge, correct, distinguish, cancel
  UNDER_REVIEW --> CONFIRMED: true conflicting independent trips
  RESOLVED --> REOPENED: genuinely new contrary evidence
  CONFIRMED --> REOPENED: corrected facts
  REOPENED --> UNDER_REVIEW
```
`CONFIRMED` still blocks publication until a separate corrective action; resolution history never wiped.

### Publication projection
```mermaid
stateDiagram-v2
  [*] --> HIDDEN
  HIDDEN --> VISIBLE: no blockers and active listing
  VISIBLE --> HIDDEN: any blocker or expiry
  HIDDEN --> VISIBLE: resolved blockers; still active
```
`visibility_reasons` is a **set**: `SOURCE_UNAUTHORIZED`, `IDENTITY_REVIEW`, `SCHEDULING_CONFLICT`, `MODERATION`, `STALE`, `STRICT_ROUTE_POLICY_MISSING`, `UNRESOLVED_LOCATION_MATERIAL`. Missing route config in MVP PERMISSIVE does **not** belong to blockers.

## Transition guards
- All changes require origin, aggregate_version, event_id and evidence.
- `EXPIRED` cannot trigger `COMPLETED`; `COMPLETED` requires signed driver/admin/accepted user evidence (future).
- `VISIBLE` requires authorization, no active blockers, current listing; admin offline not a blocker.
- New evidence may re-evaluate a case without automatically undoing manual decision; create REOPENED case.
- Rapid last-minute updates use optimistic CAS and outbox, no double-visible stale projection.

## State machine ownership
`raw-ingest` owns ingest lifecycle; `trip-core` candidate/trip; `identity-service` identity review link; `admin-service` case decisions; `publication-service` projected visibility; `execution-service` reserved for future actual ride signals; `scheduler-service` expiry jobs, not actual completion.
