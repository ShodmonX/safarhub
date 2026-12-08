# Nonfunctional Requirements, SLOs, Operations

## Reliability targets (proposed, must be calibrated)
| Dimension | MVP target / method |
|---|---|
| Data loss | No acknowledged message lost due to handler bug; outbox/inbox integration evidence |
| Ingest availability | 99.5% monthly (proposed) for authorized sources; allow Telegram outages |
| Search freshness | p95 message-to-publication under 2 minutes excluding admin review and consent holds |
| Public search latency | p95 < 1.5 seconds on representative sample workload |
| Duplicate safety | 0 duplicated canonical trips on identical event replay in acceptance suite |
| Policy propagation | p95 active re-evaluation < 5 minutes after config update |
| Expiry | p95 removal within 2 minutes of policy-derived expiry instant |
| Backup RPO/RTO | target RPO 15min, RTO 4h **if** PITR infra and drill meet it; otherwise declare actual achieved figures |
| Compliance | 100% AI dispatch events have valid consent/authorization evidence |
| Production release | 100% prod image digests have approval actor and successful test promotion record |

Do not claim targets as achieved before load tests and recovery drills. Alerts: consumer lag, DLQ depth, unprocessed outbox age, source auth revocation breach, stale search projection, DB replication/PITR failures, image signature mismatch, manual approval bypass, malformed event rate, LLM spend/timeout.

## Observability
Structured JSON logs with `service, env, event_id, aggregate_id, correlation_id, causation_id, rule_version, latency_ms`; prohibit raw ad/phone logging by default. Metrics: `events_received_total`, `outbox_oldest_age_seconds`, `consumer_redeliveries_total`, `messages_dlq_total`, `llm_parse_total{result}`, `policy_missing_total`, `hidden_by_reason_total`, `trip_false_merge_review_total`, `search_latency_seconds`, `release_approval_total`.

Distributed tracing optional OpenTelemetry; Prometheus+Grafana and log aggregation via Loki or similar. Separate dashboards for test and prod. Exemplar alerts lead to [operations-runbook](../03-delivery/operations-runbook.md).

## Capacity/scaling
AI extractor workers scale independently from high-throughput listeners. Queue backpressure prevents CPU/budget exhaustion. Split same logical service into multiple workers using queue prefetch and versioned idempotency, not shared local state. Start vertical and scale after measured telemetry. Cost limit per model/provider with circuit breaker and rules-only mode; no covert bypass of Telegram throttling.
