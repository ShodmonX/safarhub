# CI/CD: Dev → Test → Human-Approved Prod

## Primary principle
User requires: **every push deploys automatically in `test`, every `main` push invokes full prod release pipeline, and physical prod deployment must ask/receive explicit authorization.** `main` push therefore creates a **pending release candidate**, not automatic prod mutation.

```mermaid
flowchart LR
  DEV[Local dev + tests] --> PR1[PR feature to test]
  PR1 --> TESTPUSH[test push]
  TESTPUSH --> CI[CI + build + GHCR digest]
  CI --> TDEP[Test auto deploy + Alembic + smoke]
  TDEP --> PROOF[Test evidence: digest/tree_sha]
  PROOF --> PR2[PR test to main]
  PR2 --> MAIN[main push: candidate workflow]
  MAIN --> GATE{Authorized human approves exact digest?}
  GATE -->|No| HOLD[No production change]
  GATE -->|Yes| PROD[Deploy same digest + safe migrate]
  PROD --> HEALTH[Smoke + metrics + audit]
  HEALTH --> ROLLBACK[Rollback if failed]
```

## Pull request and branch rules
- `main`: require PR and checks, no force push, restrict bypass, review minimum one if possible, signed commits/tags where supported.
- `test`: CI before deploy; optional protected PR, no untrusted forks with write secrets; all pushes deploy only if checks pass.
- Concurrency: serialize deployment per `(service, environment)`, don't cancel running DB migrations mid-migrate.
- `GITHUB_TOKEN` minimal permissions; avoid `pull_request_target` execution of untrusted code; pin Actions/reusable workflows to immutable SHA in production.

## Test workflow — illustrative only
```yaml
name: service-pipeline
on:
  push:
    branches: [test, main]
  pull_request:
    branches: [test, main]
permissions:
  contents: read
  packages: write
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - run: echo "REFERENCE: checkout pinned SHA, lint, pytest, contracts, security"
  build-and-test-deploy:
    if: github.event_name == 'push' && github.ref == 'refs/heads/test'
    needs: [verify]
    runs-on: ubuntu-latest
    environment: test
    concurrency: ta-service-test
    steps:
      - run: echo "REFERENCE: build immutable image, push GHCR, deploy test, Alembic, smoke, record digest/tree SHA"
  candidate-only:
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    needs: [verify]
    runs-on: ubuntu-latest
    steps:
      - run: echo "REFERENCE: verify digest/tree against tested artifact, create pending production candidate, NEVER DEPLOY"
```
**Not deploy-ready YAML.** The `run: echo` placeholders explicitly indicate design points; real scripts/security integration must be implemented/tested before use. The production gate is in separate [production-approval.md](production-approval.md).

## Deployment algorithm
1. Validate approved source rights/config and event compatibility.
2. Validate image registry digest and signed/provenance metadata; pull digest (not latest tag).
3. Acquire host-side per-service deployment lock; capture existing image digest, release manifest and migration revision.
4. Confirm PostgreSQL backup/PITR readiness; run separately privileged `alembic upgrade head` **only in owner schema** before service switch, using expand/contract compatible migrations.
5. Drain worker consumers gracefully; update only targeted Compose service (without recreating infra peers).
6. Health/readiness test: app, broker, DB migration, dependencies; smoke with synthetic/authorized data.
7. Record deployment audit: environment, digest, commit, tree hash, actor, migration ID, previous digest and health.
8. Failed health -> rollback app image to previous digest; DB migrations often not safely reversible — use forward fix and compatibility plan.

## Deploy boundaries
Service-specific Compose projects on shared pre-provisioned `ta-<env>-backend` network; foundational Postgres/RabbitMQ live in separate environment-managed infra Compose stack. Avoid every service pipeline running `docker compose down` on the whole platform. Config/messaging topology release owned by `ta-infrastructure` with safe migrations.

## Hard gates before prod
- Success test deployment of **same digest** and same source-tree fingerprint.
- Contract compatibility matrix green; no unresolved P0 security, AI/Telegram permission gate green.
- Approved migration runbook and restorable backup.
- Separate authorized prod release operator action; failure of gate means no prod credential access.

## Resource / cost considerations
GitHub Actions minutes, GHCR bandwidth and self-hosted runners have plan/policy costs; verify entitlement. Self-hosted runners on prod servers are high-risk when processing untrusted PR code; preferred deploy is restricted remote agent or isolated hardened runner with allowlisted release control.
