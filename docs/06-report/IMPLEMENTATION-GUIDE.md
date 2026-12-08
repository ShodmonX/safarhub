# Implementation Guide for Codex / Developers

## Work order
Never start by writing all service business code at once. Define source authorization and event envelope first, then each context's acceptance tests. Enforce all `ACCEPTED` ADR invariants mechanically. Write migration only for the owner schema.

## Service definition of done
- [ ] `README` with owned responsibilities, inputs/outputs, no forbidden dependencies
- [ ] pinned dependency lock, Dockerfile and Compose dev service
- [ ] JSON Schema for emitted/consumed events + version/contract tests
- [ ] transactional outbox/inbox where DB-owning event publisher/consumer
- [ ] restricted DB schema role + Alembic and migration test
- [ ] health/readiness endpoints, structured redacted logs, metrics
- [ ] unit/property/integration tests for relevant BR/INV/S IDs
- [ ] CI test push automatic deploy, main push candidate only, test evidence digest
- [ ] secrets externalized; no test/prod cross-contamination
- [ ] source/AI authorization gate tested (if data handling service)

## Suggested epic graph
```mermaid
flowchart TD
  E0[EPIC-00 rights + contract + dev/test/prod infra] --> E1[EPIC-01 source adapter and raw ingest]
  E1 --> E2[EPIC-02 pre-dedup + extraction adapter]
  E2 --> E3[EPIC-03 time/place resolver]
  E3 --> E4[EPIC-04 identity + trip candidates]
  E4 --> E5[EPIC-05 route-policy + scheduling]
  E5 --> E6[EPIC-06 admin cases + publication]
  E6 --> E7[EPIC-07 search bot + expiry]
  E7 --> E8[EPIC-08 full reliability + security + prod release]
```

## Agent instructions (copy into service AGENTS.md as needed)
> Read `/README.md` and the latest Taxi Aggregator spec before proposing code. Distinguish ACCEPTED and PROPOSED ADRs. Never hardcode named routes or default times. Route policy missing in MVP must not block trip acceptance/publication alone. Keep listener free of pre-dedup/LLM imports. Messages via versioned RabbitMQ contracts with idempotent outbox/inbox. No cross-service ORM access. Production deploy only manual approval of tested image digest. Never process unauthorized Telegram data/AI inputs. Tests must cite the BR/INV/Scenario IDs they enforce.

## Code review checklist
Any PR adding `if destination == 'X'` or `time_type='PERIOD' -> 07:00` or unconditional `completed` on expiry fails. Any direct DB table import from a sibling service fails. Any workflow that deploys prod automatically on `main` push without explicit human gate fails. Any LLM submission without valid source and AI processing permission fails.
