# Contract, Migration & Compatibility Tests

## Producer contract suite
- Every event conforms to owner JSON Schema and versioned envelope.
- `event_id`, `aggregate.id`, `aggregate.version`, `correlation_id`, `occurred_at` required.
- Payload does not contain plaintext PII unless explicitly approved purpose and encrypted channel; pointer-based default.
- Old consumers tolerate optional new fields; unknown enum values treated conservatively, not silently accepted as safe.
- Breaking field semantics require versioned event name, dual publishing and transition window.

## Consumer contract suite
- Current + N-1 schema fixtures, duplicate delivery, missing optional data, out-of-order aggregate versions, revoked source and invalid schema.
- Must persist inbox before ack; retry transient DB/broker errors and DLQ poison events with reason.
- No direct owner schema access; tests connect with the real restricted PostgreSQL role and verify permission denied on other schemas.

## Schema migration tests
- Apply Alembic from last released revision and from empty DB where appropriate.
- Validate `alembic heads`, duplicate migration race, default privileges, index lock timeouts and backward compatible old-code execution on expanded schema.
- Data backfill test with sample non-ASCII place names and nullable unknown duration.
- Rollback only application digest; assert no migration requires immediate destructive DB downgrade.

## Release protection tests
- Prod deploy credential absent from service repo workflows.
- GitHub candidate manifest tampering, expired candidate, wrong main tree, wrong image digest, skipped test and unauthorized approver all fail.
- Re-deploy same digest idempotent; concurrent services cannot recreate shared infra Compose project.

## Evidence retention for quality
CI stores checksums/attestations, test result summary, migration logs sanitized, approval actor ID, test deployment link and production observed digest. Include a readiness checklist sign-off before first production exposure.
