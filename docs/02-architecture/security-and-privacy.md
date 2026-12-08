# Security, Privacy, Trust Boundaries & Threat Model

## Critical external constraint
Telegram ToS/Content Licensing prohibits scraping/indexing/harvesting for unauthorized purposes and specifically restricts using platform data for AI models/deployment, with narrowly described exceptions involving individual explicit informed consent. Merely joining a group or receiving forwarded ads is not a guarantee that aggregation/LLM processing is permitted. Source authorization + AI rights assessment is **release gate**, not a disclaimer. See [telegram-compliance.md](../05-research/telegram-compliance.md).

## Threats and controls
| Threat | Control |
|---|---|
| Unauthorized group/channel data collection | Source allowlist + consent/permission registry with expiry, purpose, revocation |
| Posting user is not the driver | Contact/driver separate; suspicious identity hidden; no phone-based auto verification |
| Phone/Telegram PII leak | Encrypt, redact logs, scoped display, retention, subject request handling |
| LLM prompt injection in advert text | Treat as untrusted data, strict JSON schema, fixed prompts, no tool execution, output validation |
| LLM/provider data exposure | Only allowed, minimized input; DPA/settings review, no AI data training, approved provider / local fallback |
| Stolen MTProto session | Root-only mounted secret, encrypt at rest, restrict listener account, isolate sessions, rotate/revoke |
| Spoofed RabbitMQ event | TLS, per-service account/vhost permissions, auth on internal APIs, signed admin actions if necessary |
| Replay/duplicate | UUID event IDs, inbox unique, aggregate version monotonic, idempotency |
| Secrets in CI logs/image | GitHub Secrets scoped to environment/release repo; no `set -x`, no build args for secrets; mounted files |
| Prod deploy bypass | No prod deploy credential in untrusted service workflows; independent release controller/manual gate |
| SQL injection / permissions | SQLAlchemy parameterization, per-service schema roles, no runtime DDL |
| Bot enumeration and spam | Rate limiting, anti-scraping display controls, source attribution based on permission |
| Unauthorized admin action | MFA, explicit RBAC, immutable audit, expected versions, reconciliation |
| Data leakage across environments | Separate DBs, RabbitMQ vhosts, bot tokens, Telegram sessions and host networks |
| Retained withdrawn content | Revocation event, purge/suppress pipeline, deletion evidence and encrypted backup expiry process |

## Admin RBAC (proposal)
`SOURCE_ADMIN` manage allowed sources/consent; `ROUTE_EDITOR` configure route policies; `REVIEWER` resolve identity/trip cases; `RELEASE_APPROVER` approve prod artifacts; `AUDITOR` read redacted decisions; `OPS` replay DLQs and manage incidents. Avoid single bearer bot token as all-powerful admin.

## Data retention defaults — proposals, not legal determination
- Raw Telegram text: only for authorized sources; target 14 days after trip expiration (tune for evidence/legal needs).
- Canonical public trip: 30–90 days archival retention, no exposure after expiry.
- Admin decision audit: proposed 365 days, pseudonymized where possible.
- Consent/revocation evidence: needed for compliance, limited minimal form.
- Logs: 7–30 days, no raw payload/phone. Encrypted backups expire on schedule; deletion requests reconcile archival copies where required.
**All durations require actual privacy/legal review.**

## Trust boundary diagram
```mermaid
flowchart LR
  EXTERNAL[Telegram external content] --> GATE[Authorization + Consent Gate]
  GATE --> INGEST[Raw Ingest]
  INGEST --> DEDUP[Pre-AI Dedup]
  DEDUP --> AIGATE[AI Permission Gate]
  AIGATE --> LLM[LLM Provider / Local Extractor]
  INGEST --> DOMAIN[Domain Services]
  LLM --> DOMAIN
  DOMAIN --> PUBLIC[Bot Public Read Model]
  ADMIN[Admin MFA RBAC] --> DOMAIN
```

## Production go/no-go
No valid source rights → no ingestion. No AI rights → extractor AI path disabled; allowed alternate deterministic parser/opt-in submissions only. Required privileges must be verifiable and revocable. Legal consultation recommended for Uzbekistan PII and data hosting rules before launch; no unsupported conclusion about domestic hosting is asserted here.
