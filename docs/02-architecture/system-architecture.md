# System Architecture (logical + physical)

## System context
```mermaid
flowchart LR
  SOURCE[Approved Telegram groups] --> LISTENER[MTProto user session]
  USERS[Passengers / Search users] --> SEARCH[Search Telegram Bot]
  ADMIN[Administrator] --> ADMINUI[Admin API/Bot]
  LISTENER --> INGEST[Raw ingest and member permission]
  INGEST --> MQ[(RabbitMQ)]
  MQ <--> CORE[Domain Services]
  CORE --> MQ
  CORE --> PG[(PostgreSQL: schema-per-service)]
  SEARCH --> READ[(Search projection)]
  ADMINUI --> CORE
  AUTH[Source authorization + AI rights] --> LISTENER
  AUTH --> CORE
```

## End-to-end flow
```mermaid
flowchart TD
  TG[MTProto listener] -->|internal source observation| RM[Raw Ingest + Permission Gate]
  RM -->|raw.message_persisted.v1| PD[Pre-AI Dedup]
  PD -->|pre_dedup.parse_required.v1| EX[LLM Extractor / Parser Strategy]
  PD -->|pre_dedup.reuse_suggested.v1| LC[Location & Time Resolver]
  EX -->|extraction.completed.v1| LC
  LC -->|candidate.normalized.v1| ID[Identity Resolution]
  ID -->|identity.assessed.v1| TC[Trip Core]
  TC -->|trip.created.v1 / trip.updated.v1| SC[Scheduling / Route Policy]
  SC -->|scheduling.assessed.v1| PUB[Publication Projector]
  TC -->|trip.created.v1 / trip.updated.v1| PUB
  PUB -->|listing.published.v1 / listing.hidden.v1| R[(Search Store)]
  ADM[Admin Service] -->|admin.decision_recorded.v1| TC
  SC -->|policy.route_config_requested.v1| ADM
```

### Data boundary
Each box's state is private. No direct SQL join from service A to B; query via event-backed read model or narrowly scoped internal API where synchronous response truly required. RabbitMQ exchange isn't persistent domain truth; PostgreSQL owns authoritative records. Read models are rebuildable from snapshots/retained domain events (or read APIs plus replay) under retention constraints.

### Proposed stack
- Python 3.12+ / FastAPI for API services, `aio-pika` or another maintained AMQP client; worker process per container; Telethon or compatible MTProto for listener **only if legally authorized**.
- PostgreSQL 16+; SQLAlchemy 2.x / Alembic per owner; optional `pg_trgm`, PostGIS later.
- RabbitMQ (durable queues, manual ack, publisher confirms, DLX; quorum queues only with enough nodes / appropriate operational cost).
- Redis **optional**, only for short-lived cache/rate limiting. Never domain source of truth or correctness prerequisite.
- Docker Compose per service plus isolated infra; GHCR immutable digests; GitHub Actions; reverse proxy TLS; Prometheus/Grafana/Loki/OTel optional phased.
- `Pydantic` validation, `pytest`, contract tests and OpenAPI; centralized dependency lock/SBOM scanning.

### Anti-coupling invariants
- Listener may depend on shared event envelope library, never on LLM prompt/dedup schema/source code.
- Pre-Dedup is an autonomous broker consumer/producer; it does not need caller RPC from listener.
- LLM extractor can be fully disabled or replaced by rules parser without altering listener.
- Policy data can be missing, and its absence never turns into zero duration.
- No service shares SQLAlchemy ORM models directly; published events and shared primitive types only.
- Every cross-service API/event is versioned; two service revisions may run together during rollout.

### Production boundaries
`dev` on local machine with synthetic sanitized data. `test` and `prod` servers can physically be separate hosts or strongly isolated nodes; **prod and test databases/brokers/vhosts/user creds/session tokens do not share**. Test listener never ingests production groups by default. Security, IAM and source authorization must be evaluated before any non-synthetic ingestion.
