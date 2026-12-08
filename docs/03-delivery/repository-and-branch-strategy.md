# Repository, Branch & Version Strategy

## Requirement interpretation
Each independently deployable **module** has its **own GitHub repository**, `test` and `main` branch. `dev` means developer local branch/feature workspace (not an always-on public environment). This avoids long-lived per-service branch collisions in a single monorepo and allows truly independent deployment. Shared infra, contracts and release-control each have separate repo.

```text
ta-telegram-listener        test | main | feature/*
ta-raw-ingest              test | main | feature/*
ta-pre-dedup               test | main | feature/*
ta-extractor               test | main | feature/*
ta-resolver                test | main | feature/*
ta-identity                test | main | feature/*
ta-trip-core               test | main | feature/*
ta-route-policy            test | main | feature/*
ta-scheduling              test | main | feature/*
ta-admin                   test | main | feature/*
ta-publication             test | main | feature/*
ta-search-bot              test | main | feature/*
ta-scheduler                test | main | feature/*
ta-contracts               test | main (JSON schemas, protobuf optional)
ta-infrastructure          test | main (Compose networks, env topology)
ta-release-control         main protected (prod approvers only)
ta-dev-workspace           main (local checkout/Compose orchestration)
```

## Developer flow (per service)
1. Create `feature/*` from latest `test`; local dev Docker Compose with synthetic fixture; PR to `test`, optional review.
2. `test` push triggers CI (lint/type/unit/security/contract tests) -> image build -> GHCR digest -> auto test deploy -> Alembic safe migration -> smoke/integration -> release candidate record.
3. After test acceptance, PR `test` -> `main` (or release cherry-pick with explicit mapping) with source-tree digest/diff documented. Require protected branch checks and human review if plan permits.
4. `main` push CI triggers verification/build metadata and **prod candidate**, not prod apply.
5. Authorized release approver manually selects exact tested digest in `ta-release-control`; gate validates test pass, source tree equivalence, contract compatibility and migration plan; only then prod deploy runs.

## Why immutable promotion
A merge commit can change git commit SHA while resulting source tree stays identical. Store both `test_commit_sha`, `tree_sha`, `image_digest`, `test_deployment_id`; verify `main` source tree hash equals tested `tree_sha` or run a fresh supervised test and obtain a new digest. Never silently rebuild a different image for prod. An independent deployment is identified by OCI digest, not mutable `latest` tag.

## Cross-service compatibility
`ta-contracts` versions independent of implementation. All event schema changes require producer/consumer forward/backward compatibility tests. For breaking changes, deploy consumers first, dual-publish V1+V2, then disable V1 after transition. A service can deploy to test while peers remain prior versions; integration suite covers N-1 / N+1 as feasible. Production rollout scheduled with compatibility matrix and blockers.

## Repo templates (proposal)
```text
src/<service>/
tests/{unit,integration,contract,e2e}/
alembic/versions/ (only DB-owning services)
Dockerfile
compose.dev.yml
.github/workflows/{ci.yml,deploy-test.yml,release-candidate.yml}
AGENTS.md
README.md
```
Non-secret `.env.example` and contract schemas may be committed. Real `.env`, Telegram session, API keys and DB password must not be committed. `CODEOWNERS`, `Dependabot`, lockfiles and pinned actions enabled.
