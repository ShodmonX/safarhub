# Domain & System Invariants

## Evidence / identity
- **INV-001:** Every normalized fact references at least one immutable raw/authorized evidence version.
- **INV-002:** `source, message_id, edit_version` unique ingestion and stable trace reference.
- **INV-003:** Reprocessing same event does not produce multiple canonical observations.
- **INV-004:** A driver identity is not assumed from phone/Telegram sender alone.
- **INV-005:** Identity merge/split does not destroy pre-merge evidence; reversible link history.
- **INV-006:** Multi-trip text may create multiple candidates, each with separate extraction span.
- **INV-007:** Repeated text on new date not automatically dropped.
- **INV-008:** No cross-source contact leak without permission.

## Time / place / route
- **INV-009:** `PERIOD` and `UNKNOWN` not silently converted to exact timestamps.
- **INV-010:** `INFERRED` value retains raw phrase, timestamp anchor and resolver version.
- **INV-011:** All timestamp comparisons use timezone-aware instants.
- **INV-012:** Missing route duration stays NULL (never zero or guessed).
- **INV-013:** Policy absence not grounds to block MVP under PERMISSIVE.
- **INV-014:** STRICT behavior configurable and audited; no silent toggle.
- **INV-015:** Named locations and static route durations do not exist in algorithm branches.
- **INV-016:** Trip stops and sequence may be unknown; no automatic inferred order treated as confirmed.
- **INV-017:** Scheduling assessment stores route policy revision (or MISSING).
- **INV-018:** `INDETERMINATE` cannot be exposed as `FEASIBLE` or `INFEASIBLE`.

## Lifecycle / visibility
- **INV-019:** Listing expiry never asserts execution completed.
- **INV-020:** Actual completed requires trusted confirmation evidence.
- **INV-021:** One trip can have many observations; link creates no new trip without matcher decision.
- **INV-022:** Any active blocking visibility reason implies `public_visible=false`.
- **INV-023:** Route policy missing alone does not block publication under PERMISSIVE.
- **INV-024:** Conflicting trips from confirmed same driver with insufficient travel time are hidden until review.
- **INV-025:** Unknown period intersection triggers review only where scheduling uncertainty is material; no invented exact overlap.
- **INV-026:** Stale source re-forward cannot resurrect expired trip automatically.
- **INV-027:** Every manual resolution is actor+reason+evidence+expected version audited.

## Concurrency / delivery / deployment
- **INV-028:** Cross-service event processing is idempotent by `event_id` and aggregate version.
- **INV-029:** Transactional outbox event and state mutation commit atomically.
- **INV-030:** RabbitMQ consumer only ack after durable processing (including deduped no-op).
- **INV-031:** DLQ/replay has traceability and audit; no silent drop.
- **INV-032:** Service can only migrate/modify owned schema; no runtime cross-service DB writes.
- **INV-033:** No unauthorized source messages or data without AI permission go to LLM queue.
- **INV-034:** `test` and `prod` secrets, queues, vhosts, databases and listener sessions are isolated.
- **INV-035:** Prod deploy requires authorized manual approval for exact tested image digest.
- **INV-036:** Every production migration has backup/PITR readiness, compatibility check, outcome audit.
- **INV-037:** Runtime events are versioned and backward-compatible during independent releases.
- **INV-038:** Source revocation/deletion is propagated to raw store and search projections as permitted/required.
- **INV-039:** Admin offline does not reduce MVP source processing throughput solely due to missing route config.
- **INV-040:** No customer-facing claim of guaranteed seat, completion, or verified driver without evidence.

## Mechanical enforcement
- PostgreSQL unique constraints and FK for INV-001/002/003/021; NULL/check for duration; RBAC for INV-032.
- Domain unit tests for INV-009/012/018/019/024; property-based testing near midnight/buffer boundaries.
- Outbox, dedup inbox, durable confirms for INV-028/029/030; deliberate broker-failure integration tests.
- Release controller authorization + immutable manifest + audited dispatch for INV-035; non-bypassable server deploy key.
- Auth/consent registry before ingestion and before AI submission for INV-033/038.
