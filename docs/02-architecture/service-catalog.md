# Service Catalog & Ownership Matrix

One deployable **service** = one Docker container/process group (worker and API could be separate containers of same bounded context if scaling requires). No business-rule logic in Telegram Listener. Each service independently versioned/released from its own repo.

| Service / repo suggestion | Ownership | Inputs | Outputs | Data store |
|---|---|---|---|---|
| `ta-telegram-listener` | Source connectivity, authorized channels, event origin metadata, cursor/replay | Telegram updates, source allowlist snapshot | `source.message_observed.v1` | local durable cursor/spool only |
| `ta-raw-ingest` | Authorization gate, immutable message versions, source provenance, consent | observed event | `raw.message_persisted.v1`, rejected event | `raw` schema |
| `ta-pre-dedup` | exact duplicate fingerprints, parser cache eligibility, cheap relevance | message_persisted | `pre_dedup.parse_required.v1` or `pre_dedup.reuse_suggested.v1` | `pre_dedup` schema |
| `ta-extractor` | LLM/rules extraction as non-authoritative assertions | parse_required (authorized) | `extraction.completed.v1` | `extraction` schema |
| `ta-resolver` | time/geo normalize, aliases, provenance, ambiguity | extraction.completed | `candidate.normalized.v1` | `resolver` schema |
| `ta-identity` | source account/contact/driver association, disputes | candidate normalized, admin decisions | `identity.assessed.v1` | `identity` schema |
| `ta-trip-core` | Trip candidates, observations, assertions, dedup merge/update, lifecycle | candidate/identity, decisions | `trip.created/updated/expired.v1` | `trip` schema |
| `ta-route-policy` | Route configs, duration/buffer versions, admin config tasks | unknown route, admin update | `policy.route_updated/config_requested.v1` | `policy` schema |
| `ta-scheduling` | feasibility and pairwise conflict assessment | trip/identity/policy events | `scheduling.assessed/conflict_detected.v1` | `scheduling` schema |
| `ta-admin` | Review UI/API/bot, RBAC, action audit, config edit | review tasks/events | admin decisions, policy commands | `admin` schema |
| `ta-publication` | visibility reason set and public search projection | trip/identity/assessment/consent events | `listing.published/hidden.v1` | `publication` schema + read model |
| `ta-search-bot` | Telegram bot search, pagination, rate limiting, feedback | Telegram bot updates + read API | searches/optional feedback | `search` optional (no domain writes) |
| `ta-scheduler` | clock-triggered expiry/re-eval/retry orchestration | database cursors, policy triggers | `trip.expiry_requested`, `reassessment.requested` | own job execution state |
| `ta-ops` (optional) | metrics/dashboard/alerting | telemetry streams | ops alerts | monitoring stack |

## What is NOT MVP
- Passenger booking/matching, payment, driver trust/reviews, accurate ETA, verified GPS, ride completion detection, dynamic routing service.
- Compliant/authorized source guard **is required**, not deferred.

## Logical modules vs deployment count
The user requested separately containerized modules. To avoid unnecessary day-one operations, a service may temporarily implement multiple small internal workers **only when its bounded-context ownership is still explicit**, but the independently named modules above are the target deployable topology. During MVP, `ta-admin` can begin as admin Telegram bot/API; no GUI required.

## Ownership and communication rule
Only the owner service writes its schema, even if same PostgreSQL cluster/instance. Cross-service consistency: events, eventual consistency, transaction outbox/inbox. Shared infra repo holds RabbitMQ bindings and networks, not another service's business tables.
