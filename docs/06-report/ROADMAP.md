# Implementation Roadmap — Dependency-Ordered, No Time Promises

Vazifalar, repo/fayl joylashuvi va har bosqichni yopish dalillari [SafarHub implementatsiya rejasida](../superpowers/plans/2026-11-18-safarhub.md).

## Phase 0 — compliance, infrastructure skeleton and contracts
- Establish lawful/authorized data acquisition strategy. Start with synthetic fixtures or first-party opt-in messages.
- Create independent service repos and `ta-contracts`, `ta-infrastructure`, `ta-release-control`, dev workspace.
- Define event envelope, schema registry, Docker base image, shared observability conventions and GitHub Actions CI templates.
- Setup dev/test/prod isolations and manual prod approval negative-path tests.

## Phase 1 — reliable ingestion / observation pipeline
- Listener adapter only Telegram connection and event publish, authorization enforced; raw-ingest persistence and outbox.
- Independent pre-AI dedup, authorized extractor plugin with no-AI fallback, normalized assertion schema.
- Integration tests: edits, forwards, duplicate delivery, old-date text, unauthorized source kill switch.

## Phase 2 — domain correctness
- Places/aliases, time resolver, identity evidence graph, trip-core candidates/observations, route-policy dynamic admin tasks.
- Scheduling feasibility with duration/buffer/UNKNOWN, conflict case and visibility reason projection.
- Unit/property tests of all critical invariants and acceptance scenarios.

## Phase 3 — end-to-end MVP
- Admin API/bot for conflict and route config; search bot with freshness and contact handling.
- Expiration scheduler; visibility changes; user facing disclaimers and permissions.
- Complete test environment replay, performance load and backup restore drill.

## Phase 4 — production hardening
- Production source compliance gate and GitHub release approver ready.
- PostgreSQL restore/PITR verified, RabbitMQ failure drills, redaction and data retention, alert/runbooks.
- Approved promotion of exact tested OCI digest to prod with audit trail.

## Phase 5 — modular extensions
- Driver verification/bot self-service.
- Passenger request and match proposals, seat inventory, reservations with TTL and compensation.
- Optional route provider integration/ETA, geospatial search, reputation/safety, analytics.

## Exit criteria
Each phase requires specific passing test evidence, not elapsed weeks. If phase 0 source rights cannot be obtained, use the first-party opt-in product route; the same trip/domain architecture remains reusable.
