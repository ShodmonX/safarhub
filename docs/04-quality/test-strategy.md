# Testing Strategy & Definition of Done

## Testing pyramid
| Layer | What it proves | Tool suggestion |
|---|---|---|
| Unit / property tests | Time resolver edge cases, identity heuristic, policy missing, visibility reasons, route feasibility | pytest, hypothesis |
| Contract tests | Event schema backward/forward compatibility, API pydantic/OpenAPI, enums | jsonschema + consumer-driven tests |
| Integration | PostgreSQL real transactions, Rabbit outbox/inbox, DLQ, Alembic, bot projection | docker compose + pytest |
| E2E | Authorized synthetic Telegram fixture → listener → publish → search | dedicated test stack and mock Telegram/source |
| Performance | LLM queue backpressure, DB indices, high duplicate rate, bot read latency | locust/k6, pg_stat_statements |
| Resilience | broker crash, replay, duplicate delivery, mid-commit failure, worker kill | chaos tests in test env |
| Security | secret leak, unauthorized source, non-approver prod dispatch, PII redaction | policy-as-code + manual audit |
| Migration | old-version app against expanded schema and reverse image rollback | test database snapshot |

## Non-negotiable CI checks per service
- Formatting/lint, strict typing and unit suite.
- Pydantic+JSON Schema validation and event version compatibility.
- Dependency/container vulnerability and license scan, no secrets in git/images.
- DB owner privilege and Alembic heads consistency where relevant.
- Test image build fixed digest, signed attestation when available.
- Production: approval/digest and migration preflight. Failed/unknown gate → **no deploy**.

## Quality gates
| Gate | Requirement |
|---|---|
| GATE-001 | All accepted ADRs represented in specs/tests |
| GATE-002 | No source without rights; AI only with specific permission |
| GATE-003 | No hardcoded named routes/daily caps; absent policy nonblocking MVP |
| GATE-004 | At-least-once event delivery produces no duplicate authoritative trip |
| GATE-005 | Scheduling conflict hides independently confirmed impossible trips |
| GATE-006 | Expired does not infer completed |
| GATE-007 | Same OCI digest tested and promoted to prod with manual approval |
| GATE-008 | Safe Alembic migration, backup ready, app rollback tested |
| GATE-009 | PII never logged; access and deletion controls verified |

## Property-based test ideas
- Random timestamps around `00:00`, `06:00`, `12:00`, `18:00` and source timezone boundaries.
- Multiple equivalent aliases and ambiguous names across regions.
- Any sequence of duplicate events yields same canonical trip count.
- Any publishing blocker implies `visible=false`, regardless of order of events.
- All event reorderings converge to highest aggregate version state or trigger reconciliation, never stale public state.
- Missing duration never yields numerical feasibility derived from duration `0`.
- Changes to route policy cause deterministic affected active trip evaluations, not a global mutable hidden side effect.

## Acceptance ownership
Product owner confirms accepted scenarios; engineering implements; reviewer verifies CI/evidence; ops checks runbooks; security/legal confirms consent and release gates. A document is not a passing test. Build evidence must be linked to exact commit/tree/image digest.
