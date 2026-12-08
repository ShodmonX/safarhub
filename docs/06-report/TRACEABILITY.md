# Decision-to-Module-to-Test Traceability

| Decision | Owning module(s) | Schema/event | Test IDs |
|---|---|---|---|
| ADR-001 identity suspicion hide | identity, publication, admin | identity.assessed, visibility reasons | S-08, S-15, S-16 |
| ADR-002 no fabricated exact time | resolver | time_resolutions, candidate.normalized | S-09, S-10, S-11, S-12, S-26 |
| ADR-003 admin conflict authority | admin, trip-core | admin.decisions, conflict events | S-15, S-16, S-29 |
| ADR-004 route dynamic feasibility, no hardcoded names | route-policy, scheduling | policy.route_updated, assessments | S-04, S-05, S-24 |
| ADR-005 expired≠completed | trip-core, scheduler, publication | trip.expired, execution_status | S-13 |
| ADR-006 permissive missing-policy | route-policy, trip-core, publication | route_config_tasks; INDETERMINATE | S-01, S-02, S-03, S-04 |
| ADR-007 CI/CD RabbitMQ separation | all module repos, infra, release-control | event envelope, OCI digests | S-17, S-19, S-21, S-25 |
| ADR-008 owner boundaries and outbox | all data-owning services | owner outbox/inbox | S-17, S-25 |
| ADR-009 matcher evidence | pre-dedup, identity, trip-core | observations, assertions | S-06, S-08, S-14 |
| ADR-010 schema ownership | per-service Alembic | owner-only database roles | integration migration tests |
| ADR-011 approved prod artifact | release-control | candidate manifest, approval audit | S-19, S-20, S-21 |
| ADR-012 Telegram consent/privacy | authorization, raw-ingest, extractor | source_authorization, revoked event | S-18, S-22, S-28, S-30 |
| ADR-013 future booking | future passenger/reservation | future booking events | future tests |
| ADR-014 metrics/ops | ops, each service | structured logs/metrics | chaos/performance tests |

## Invariant enforcement routing
- `time_semantics`: resolver unit / property tests, schema NULL checks.
- `route missing`: route-policy service unit + publication integration + admin-offline E2E.
- `identity collision`: identity matcher contract + publication blocking e2e.
- `dedup`: source scoped fingerprint + trip observations unique + message redelivery.
- `message durability`: RabbitMQ publisher confirm/inbox/outbox chaos integration.
- `prod gate`: release-control negative-path tests, no credentials in service CI.
- `source rights`: live test authorization/consent checks at ingest and AI enqueue.
