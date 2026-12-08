# Production & Test Operations Runbook

## Standard operating actions
### Initial host setup
1. Provision hardened Linux host, user/service accounts, firewall, VPN and time sync; install pinned Docker Engine/Compose.
2. Create isolated `ta-test-backend` and `ta-prod-backend` networks/hosts, vhosts and credentials; **never share** secrets or sessions.
3. Deploy database/broker infra and monitoring; configure PG backups + archived WAL/PITR and RabbitMQ persistence policy.
4. Establish source authorization/AI permission registry and source allowlist before enabling listener.
5. Deploy dependent services in topology order (raw, pre-dedup, resolver, identity, trip, scheduling, publication, bots); run smoke and trace checks.
6. Validate manual prod release gate with a dry-run test and negative unauthorized dispatch.

### Test deployment on `test` push
- CI test -> immutable image digest -> deploy new service image by scoped Compose project.
- Run owner Alembic migration safely; readiness and integration tests; mark test deployment success and candidate metadata.
- Failed test: stop promotion, restore previous app image (DB compatibility assumed from expand/contract).

### Raw consent epoch migration (`0008_epoch_rollout`)
- Before migrating a deployed `0007_listener_match_time` database, quiesce in-flight `telegram-consent grant` and `telegram-consent import` commands and verify no pre-epoch CLI process remains. Keep grant/import commands quiesced until the epoch-aware raw API and CLI code are installed; the old UPSERT does not retire ciphertext from an expired collection epoch.
- Apply the raw migration, deploy the matching raw API/listener/CLI image set, run the isolated old-writer compatibility and epoch-backfill checks, then reopen grant/import operations. If the migration or image rollout cannot complete together, leave consent writes quiesced and roll forward; do not resume old consent tooling against the expanded schema.

### Production release
- See [production-approval.md](production-approval.md). No autonomous prod deploy from service repo branch push. Review release diff, authorization, DB migration and test evidence.
- On approved candidate, acquire release lock, preflight backup, migrate owner schema, pull approved OCI digest, rolling/stop-start scoped service, smoke and audit.

### DLQ handling
1. Alert on queue depth/age or repeated errors. Inspect redacted event headers and type, not PII in logs.
2. Determine transient vs poison vs revoked/unauthorized source. A revoked source message **must not** be replayed.
3. Fix consumer/schema or access, then explicitly replay by event ID with operator+reason and event dedup semantics.
4. Compare owner DB state, outbox/inbox counts and search projection counts; record incident.

### Failed Telegram listener / gaps
- Verify API permission, auth/session validity, source allowlist, broker connection, cursor and host time.
- Resume only from authorized source cursor; limit backfill and comply with API terms/rate limits. No account rotation to circumvent restrictions.
- Reconcile raw message IDs and listener observed offsets. If gap cannot be recovered, mark gap and surface quality metrics.

### Policy missing backlog
- Admin queue `route_config_tasks` shows new normalized directions and request counts. Admin offline is not failure for MVP PERMISSIVE.
- On policy update, emit event and validate affected active trips for conflicts; audit changed visibility. Do not set unknown duration to arbitrary default.

### Security incident and consent withdrawal
- Disable source at authorization registry, block listener, stop new AI dispatch, send revocation events to raw and read models; assess queued events and delete/purge per policy.
- Revoke Telegram session or API keys, rotate credentials in GitHub Secrets and runtime files, re-deploy only after source gate restored.
- Record affected sources, exposure, data subjects and lawful notification requirements with counsel.

### Incident severity
- P0: Unauthorized Telegram/AI processing; prod deploy bypass; PII exfiltration; database data loss, no backup recovery. Halt affected pipelines immediately.
- P1: Widespread visibility error, RabbitMQ DLQ high, repeated event loss risk, search unavailable.
- P2: Admin route task backlog; per-source parse degradation, isolated failed extraction.

### Recovery
- Restore drill quarterly proposal: PG base backup + WAL PITR in isolated environment and verify schema ownership/row counts; Redis rebuild if cache; RabbitMQ broker recovery + outbox replay; search projection rebuild from authorized retained source/domain data.
- RPO/RTO claims only after tests. Keep recovery secrets independent from CI worker credentials.
