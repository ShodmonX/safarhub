# Alembic Migration Ownership & Zero-Downtime Principles

## Isolation
Each DB-owning service repo maintains its **own Alembic migration directory and version table** (e.g. `trip.alembic_version`). The migration credential has DDL rights **only** on its schema. No migration can silently alter another service schema; no cross-service FK coupling.

## Release order
1. Contract compatibility for old/new app versions.
2. Backup and PostgreSQL PITR checkpoint/readiness; dry-run on test with prod-like data.
3. `alembic current`, `alembic heads`, `alembic upgrade head` in *one-off migrator container*, not every app worker startup.
4. Acquire release lock (deployment orchestration and PG advisory lock or serialized controller, defined unambiguously).
5. Apply backward-compatible **EXPAND** DDL first. Example: add nullable column/new table/index concurrently where applicable; avoid blocking table rewrites.
6. Deploy new app version; dual read/write only as required, backfill in bounded batches.
7. In a later separate approved release **CONTRACT** old columns/events once all consumers migrated.

## DDL hazards
- `CREATE INDEX CONCURRENTLY` needs explicit autocommit context; not inside standard Alembic transaction.
- Long table rewrite and `ALTER TYPE` can lock tables; assess migration lock/statement timeout, online pattern.
- Unique constraint on backfilled values requires data validation first.
- Avoid `DROP COLUMN`, `NOT NULL` with huge scans, enum hard-breaking changes in same release as code.
- Keep Alembic scripts deterministic and forward-only in normal prod recovery; `downgrade()` doesn't guarantee reversibility of dropped data.

## Ordering of independent services
No global Alembic history. If schema change affects event contract, deploy compatible consumers first then producer; data migration run by owner only. Release controller checks service contract compatibility before prod promotion. Run only one Alembic migration per service/environment at a time.

## Backups and rollbacks
Preflight: backup age check, WAL archiving/PITR checks, restore drill status; if missing fail production rollout. On app failure rollback **image digest** while DB remains at compatible expanded schema. On destructive migration failure use forward fix or verified PITR restore and coordinated whole-platform recovery, not blind SQL downgrade.

## Reference checklist
```text
[ ] migration owner/schema and credentials verified
[ ] `alembic heads` exactly expected branch state
[ ] test migration passed with existing data volume
[ ] SQL reviewed for locks/data loss/long-running index builds
[ ] backup/PITR observed healthy + restore practiced
[ ] old app/new schema compatibility demonstrated
[ ] release lock acquired
[ ] migration logs include revision and elapsed time, no credentials
[ ] post-migration validation and migration audit completed
```

Official Alembic: https://alembic.sqlalchemy.org/en/latest/branches.html and https://alembic.sqlalchemy.org/en/latest/cookbook.html
