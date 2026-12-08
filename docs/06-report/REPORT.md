# Architecture Audit & Research Report — Taxi Aggregator v0.4

**Review date:** 2026-11-18  
**Scope:** Previously accepted business decisions + requested Docker/RabbitMQ/CI/CD architecture + internet research.  
**Verdict:** **Implementation-ready baseline for authorized/synthetic data**, but **not production-launch-approved** until Telegram consent/data rights and release gate controls verified.

## 1. Executive summary
Hujjatlar dizayni main goal: bugun yoziladigan kodni ertaga route policy, admin verification, passenger booking yoki modullarni alohida deploy qilish ehtiyojlari sababli tashlab yubormaslik. **Domain facts** va **inferences**, **trip creation** va **publication**, **listing expired** va **actual completed** ajratildi. `RoutePolicy` bo'lmasa MVP qabul qilish to'xtamaydi; admin uchun asinxron task yaratiladi. Barcha joy nomlari fixture, hardcode yo'q. Docker container per module, independent GitHub service repos, RabbitMQ via versioned event contracts, independent per-service Alembic, dev-local/test/prod fully gated CI/CD.

## 2. Research outcomes
### 2.1 Similar products
- **LibreTaxi:** Telegram-first, low-friction ridesharing concept. Foydali: botga asoslangan sodda UX; farqi: bizda dastlab o'zaro bron emas, authorized ad observation + evidence + route uncertainty. https://github.com/ro31337/libretaxi
- **Compañero:** ride request, route/time, nearby driver notification, ratings; bu future booking/matching modeliga yaxshi analog. Hozirgi ad-centric pipeline bilan aralashtirmaslik kerak. https://github.com/kopytovskiy/companero-bot
- **RabbitMQ official:** publisher confirms+manual ACK and bounded retries must be explicit; brokerning o'zi exactly-once delivery bermaydi. https://www.rabbitmq.com/docs/reliability
- **GitHub official:** private repo environment required reviewer mavjudligi planga bog'liq; Free/Pro/Team uchun required reviewer faqat public repos ekanini docs ko'rsatadi. https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments
- **Telegram official:** user content harvesting va AI-related use keskin cheklangan, ayrim consent exceptionlar bor. https://telegram.org/tos/content-licensing

### 2.2 Biggest discovery — Telegram legal/platform risk (P0)
Telegram guruhidan yig‘ish va AI ishlovi uchun ruxsat doiralari alohida qayd etiladi. MTProto userbot faqat ro‘yxatdagi guruh update’larini oladi. Raw-ingest a’zoning ruxsatini tekshiradi, katalog esa AI ishlovi oldidan tegishli rozilikni qayta tekshiradi.

## 3. Confirmed requirements reflected
| Requirement | Implementation decision | Trace |
|---|---|---|
| Driver identity dubious -> hide | identity suspicion blocks publication pending admin | ADR-001, BR-023, INV-022 |
| Morning vague -> period | no exact clock guess | ADR-002, time semantics |
| 04:00 '6' = 06, 14:00 '6' = 18 | contextual inferred time, provenance retained | ADR-002, S-09/10 |
| Initial admin resolves conflict | case actions/audit; future driver bot optional | ADR-003 |
| Dynamic duration + buffer | directional policy data, no city-specific logic | ADR-004, route-policy |
| No fixed capital/day limit or fixed village route duration | rule removed entirely | ADR-004, INV-015 |
| Unknown policy accepted while admin offline | MVP PERMISSIVE, admin task async, publication unaffected alone | ADR-006, S-01/02 |
| Later strict missing-policy behavior | versioned mode switch, retains raw/candidate | ADR-006, S-03 |
| Automatic expired not completed | listing vs execution separation | ADR-005, S-13 |
| Listener independent of dedup/AI | separate containers and event contracts | ADR-007, service catalog |
| RabbitMQ per-module communication | dedicated exchanges/consumer queues, outbox/inbox | ADR-007/008 |
| Secrets GitHub | CI/deploy secret source in GitHub; mounted runtime secrets | secrets-and-infrastructure |
| Dev local / test / prod | isolated data/brokers/credentials | repo strategy, CI/CD |
| Branch-based deployment each service | repo per service with `test` and `main` | repo strategy |
| Push triggers CI/CD | test auto deploy; main pending candidate | CI/CD |
| Production approval | native env review when available, otherwise restricted release-control dispatch | ADR-011, production-approval |
| Alembic migrations | per schema owner, compatibility/expand-contract | Alembic doc |

## 4. Architecture gaps and corrections I added
| Finding | Severity | Why original approach is risky | Corrective design |
|---|---|---|---|
| Missing permission/consent | P0 | Unauthorized aggregation/AI may violate Telegram terms | Source Authorization registry + permission gates + opt-in fallback |
| GitHub environment approval might not work on private repos | P0 | Main push could accidentally bypass human review | Separate release-control repo and explicit approved digest promotion |
| Using a branch push build separately in prod | P1 | Prod image differs from tested build | OCI digest + source tree fingerprint promotion |
| Direct RabbitMQ publish after DB commit | P1 | Lost events on process crash | Transactional outbox + confirms + inbox |
| One queue shared by many consumers | P1 | Services compete for events instead of independently observing | Fan-out exchange, queue per consumer |
| Per-service database write sharing | P1 | Migration coupling/unusable modules | Schema/role ownership; no cross-schema joins/FKs |
| No replay/version contract | P1 | Independent deploys break consumers | Versioned event schemas, N-1 compatibility, replay policy |
| Admin synchronous dependency | P1 | Offline admin delays all ads | Nonblocking route policy tasks and PERMISSIVE mode |
| Route duration NULL could become 0 | P1 | False feasibility and conflicts | Explicit MISSING/INDETERMINATE |
| Pre-AI dedup dropping repeated text | P1 | New-day trips lost | Source/time scoped fingerprints, observations preserved |
| Contact == driver assumption | P1 | Dispatcher produces fake schedule conflict | Identity evidence graph with suspicion blockers |
| One status enum for everything | P1 | `EXPIRED` falsely seen as ride completed | Separate lifecycle, execution, publication reasons |
| Time inference left to LLM | P1 | Inconsistent 06/18 decisions | Deterministic policy versioned TimeResolver |
| No migrations operational checks | P1 | Destructive migrations undermine rollback | Expand/contract, backup, owner-only Alembic |
| Test may ingest real prod messages | P1 | Privacy leakage, duplicate events | Dedicated Telegram accounts and source allowlist |
| Too many independent services for MVP | P2 | Operational overhead | Shared infrastructure/templates, deploy independently, phased ownership without breaking boundaries |
| Missing SLO/observability | P2 | Silent queue lag and visibility errors | metrics, DLQ runbook, search freshness SLO |

## 5. Core technical design (proposed)
- **Python** workers/API (FastAPI/SQLAlchemy2/Alembic), Pydantic for strict contracts; MTProto adapter optional and authorized; rules parser or consent-allowed LLM worker independent.
- **RabbitMQ** topic exchanges per domain, separate queue per consumer, vhost per environment. Durable messages, confirms, manual acks, retry/DLQ, outbox/inbox.
- **PostgreSQL** own schema+role per service; at MVP one cluster acceptable, future separate DB without cross-schema coupling. Separate Alembic history per service.
- **Docker Compose** with one infra project and one Compose project per service; prod/test hosts isolated; GHCR tagged immutably by digest.
- **GitHub Actions** test push -> full CI, image, deploy test, integration/smoke; main push -> candidate; prod manual release controller approval -> deploy **same** tested digest. Secrets in GitHub, runtime mounted secrets; access restricted by repo.
- **Admin** is not in critical ingest path; route policy missing is task not blocker. `STRICT` is future explicit rollout.
- **Future passenger booking** is additive bounded context; trip core remains advert/evidence model.

## 6. Risks and mitigations
| ID | Risk | Severity | Mitigation / Owner |
|---|---|---|---|
| R-01 | Telegram licensing/AI compliance | CRITICAL | Product/Legal: source rights, per-user consent where required, Telegram clarification, disabled pipeline until resolved |
| R-02 | Prod unauthorized deployment | CRITICAL | DevOps: controlled release repo + audit + actor verification; no service prod creds |
| R-03 | PII/Telegram session compromise | CRITICAL | Security: scoped runtime secrets, crypto, rotation, no logs |
| R-04 | False trip merge creates wrong search and conflicts | HIGH | Domain: evidence-based matcher, review, reversible link history |
| R-05 | Postgres migration locks/data loss | HIGH | DBA: migration reviews, online indexes, expand-contract, tested PITR |
| R-06 | Broker crash/data loss illusion | HIGH | Backend: transactional outbox/inbox + chaos tests |
| R-07 | LLM hallucinations/incorrect time | HIGH | Resolver: strict schema, deterministic time/location validation |
| R-08 | Admin backlog grows | MEDIUM | Ops: asynchronous task with priority and monitoring; MVP permissive only |
| R-09 | Service proliferation/infrastructure complexity | MEDIUM | DevOps: reusable workflow/templates, shared infra, automated contract testing |
| R-10 | Consumer version skew | HIGH | Contracts: producer/consumer compatibility matrix; v2 dual path |
| R-11 | Multiple copies of PII in events/read projections | HIGH | Security: IDs and reference fetch; retention/erasure propagation |
| R-12 | Source polling/outages/rate limits | MEDIUM | Authorized cursor/replay and backpressure, never evasion |

## 7. What is confirmed vs designed here
**User-confirmed:** business ADR-001 through 007, especially route/permissive/publication behavior, three env and manual prod approval.  
**Architecture proposals needing review:** exact service split, schema-per-service rather than DB-per-service, GHCR, Compose deployment controller, retry policies, SLO thresholds, retained durations, consent schema mechanics, future booking APIs.  
**Hard external gate:** platform/AI rights, private repo approval feature verification, real secrets/network configuration. No claim the solution is already production-ready.

## 8. Completion criteria before writing production code
1. Accept/refine proposed ADRs 008–014 and review open decisions P0/P1.
2. Set up synthetic / first-party-authorized test source; verify Telegram terms compliance separately.
3. Freeze event envelope and source authorization/check interface; build service template and contract tests.
4. Prove missing-policy happy path, identity suspicion hide, 06/18 time inference, expiry not complete, Rabbit duplicate crash recovery.
5. Demonstrate auto test deploy and explicit approved prod digest deploy in isolated staging run.
6. Run PostgreSQL restore and release rollback drills; record actual metrics and update SLOs.

## 9. Final recommendation
Proceed **contract-first, test-first** with separated listening, pre-AI, extraction, domain and publication components. Preserve every accepted user business decision as an invariant test. Do not begin real Telegram bulk scraping/AI processing until explicit platform/data processing permission is resolved. This guarantees that if source acquisition, LLM provider, route policies or future booking features change, the **canonical trip domain and events remain reusable**.

## 10. References
See [source-register.md](../05-research/source-register.md) and [comparative-projects.md](../05-research/comparative-projects.md) for URLs and research limits.
