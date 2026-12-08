# RabbitMQ Topology, Reliability & Event Lifecycle

## Exchange and routing topology

Lokal stack uchun amaldagi exchange, routing key va consumer ro‘yxati `ta-contracts/topology/v1.json` da yuritiladi. Quyidagi jadval arxitektura baseline’ini jamlaydi.
Per environment **distinct RabbitMQ vhost** (`/ta-dev`, `/ta-test`, `/ta-prod`) with unique application credentials and no cross-env bridge.

| Exchange | Type | Routing key examples | Consumers |
|---|---|---|---|
| `ta.source.events.v1` | topic | `source.message_observed.v1` | raw-ingest |
| `ta.raw.events.v1` | topic | `raw.message.persisted.v1`, `raw.message.revoked.v1` | pre-dedup, compliance projector |
| `ta.processing.events.v1` | topic | `pre_dedup.parse_required.v1`, `extraction.completed.v1`, `candidate.normalized.v1` | extractor, resolver, identity/trip |
| `ta.identity.events.v1` | topic | `identity.assessed.v1`, `identity.review_required.v1` | trip, admin, scheduling |
| `ta.trip.events.v1` | topic | `trip.created.v1`, `trip.updated.v1`, `trip.expired.v1` | scheduling, publication |
| `ta.policy.events.v1` | topic | `policy.route_config_requested.v1`, `policy.route_updated.v1` | admin, scheduling |
| `ta.scheduling.events.v1` | topic | `scheduling.assessed.v1`, `scheduling.conflict_detected.v1` | publication, admin |
| `ta.admin.events.v1` | topic | `admin.conflict_resolved.v1`, `admin.identity_corrected.v1` | owners |
| `ta.publication.events.v1` | topic | `listing.published.v1`, `listing.hidden.v1` | search projection, metrics |
| `ta.dlx.v1` | topic | `<service>.failed.v1` | quarantine/DLQ handler |

**Queues are named for consumers, not for publishers**: `ta.trip-core.candidate-normalized.q`, `ta.publication.trip-updated.q`. Each consuming service gets its own queue for same fan-out event. Publishing to an exchange without bound queue must be detected with publisher mandatory return handling; never assume confirm proves a consumer received it.

## Message envelope
```json
{
  "event_id": "uuid",
  "event_type": "trip.updated.v1",
  "schema_version": 1,
  "occurred_at": "2026-11-18T16:00:00Z",
  "published_at": "2026-11-18T16:00:01Z",
  "producer": "ta-trip-core",
  "environment": "test",
  "aggregate": {"type": "trip", "id": "uuid", "version": 17},
  "correlation_id": "uuid",
  "causation_id": "uuid",
  "traceparent": null,
  "payload": {"trip_id": "uuid", "change_type": "TIME_UPDATED"}
}
```
- PII should be **pointers/IDs**, not raw phone/text payload. Use owner read API when absolutely needed, authorized and time-limited.
- Upward-compatible additions within v1 allowed; breaking changes -> `v2` with parallel consumers/dual publish during migration.
- Header contains `source_authorization_revision` for data provenance; consent checked at **both** ingestion and AI dispatch.
- `aggregate.version` increases monotonic per owner; cross-service delivery ordering not assumed.

## Delivery algorithm (mandatory)
1. Owner commits state + outbox event in same PostgreSQL transaction.
2. Outbox publisher sends persistent message to durable exchange/queue, using publisher confirms + mandatory returns; marks sent after confirm.
3. Consumer receives, checks event ID in local inbox; processes within transaction and stores inbox receipt; commits; only then `basic.ack`.
4. On transient error, bounded delayed retry with exponential backoff, jitter and attempt count. On irrecoverable schema/consent error, audited DLQ or reject without requeue.
5. Redelivered event is idempotent no-op. Replay requires explicit permission, correlation and reason.

## Queue durability and availability
- Single-node RabbitMQ with durable classic queues is acceptable MVP trade-off **if** recovery and backups are documented; not HA.
- If operating ≥3 nodes, consider quorum queues for critical durable workloads. Do **not** claim a single-node quorum queue is highly available.
- Per service prefetch/concurrency; TTL only when loss acceptable. No blanket per-message TTL on source of truth.
- Retry queues and DLX per service. Avoid immediate `nack(requeue=true)` poison message loops.
- Separate critical real-time queue vs expensive AI queue, so LLM bottleneck does not block listener/raw ingest.

## Ordering and consistency
- No global total order. For a given trip, use `aggregate_version` and CAS. If version gap, request owner snapshot/replay; do not apply outdated read projection.
- Saga/process manager for future multi-step booking; don't introduce distributed DB transaction.
- Each service's DB is truth; RabbitMQ is transport. Recover via owner outbox/snapshot, respecting data deletion/legal rights.

## Broker outage handling
Listener has bounded encrypted spool and replay cursor for transient disconnection. Raw-ingest uses outbox. If broker unavailable, backpressure and alert; reject sources above safe queue limit instead of silently discarding. No Telegram anti-rate-limit bypass or multi-account rotation hacks.

## References
[RabbitMQ Reliability Guide](https://www.rabbitmq.com/docs/reliability), [Publisher Confirms](https://www.rabbitmq.com/docs/confirms), [Quorum Queues](https://www.rabbitmq.com/docs/quorum-queues).
