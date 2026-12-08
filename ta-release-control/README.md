# SafarHub release control

Run the release checks with `SAFARHUB_ENV=test make check` at the workspace root. Build the host-side CLI and workload images with Docker.

```sh
docker build -f ta-release-control/Dockerfile -t safarhub-release-agent:local .
docker build -f .github/Dockerfile.raw-ingest -t safarhub-release-raw:local .
docker build -f ta-admin/Dockerfile -t safarhub-release-admin:local .
docker run --rm safarhub-release-agent:local --help
```

## GitHub and host configuration

Configure protected, squash-only `test` and `main` branches in the service repository. Require the PR checks, restrict bypass, and disallow force pushes. The protected test pipeline publishes the validated raw-ingest commit to GHCR. The test host pulls the immutable digest, verifies the image's source commit and tree, runs the owner migration and smoke, and signs a receipt. Its durable ledger enumerates the protected `test` first-parent chain in order and records failed or missing CI.

Copy `ta-release-control/.github/workflows/deploy-prod.yml` to `.github/workflows/deploy-prod.yml` of the private release-control repository. Protect `main` and restrict write access to release operators. Configure `SAFARHUB_PRODUCTION_URL` and `SAFARHUB_OIDC_AUDIENCE` as repository variables. The host trusts the repository's numeric ID, protected `main`, the exact workflow reference and commit SHA, and numeric operator IDs. Update the host pin through host administration when the approved release-control commit changes. Expose only `/deploy` and `/rollback` via TLS and keep request headers and bodies out of the proxy logs. [GitHub OIDC claims](https://docs.github.com/en/actions/reference/security/oidc)

Build and run the agent on isolated test and production hosts. Use an engine dedicated to the environment and a host-controlled Docker configuration with GHCR read access. Store secrets and production evidence outside the repository. Mount configuration and secret directories read-only into the agent, mount a separate writable state directory, and expose the engine socket only to the agent. Compose secret source paths must point to the correct files on the engine host.

The agent takes `--config /config/agent.json`. Set `state`, `github_token_file`, and `services.<service>.repository`, `repository_id`, and `hooks_dir` (normally `/opt/safarhub/hooks`). Use a GitHub credential with contents and Actions read access. The test config also sets `test_baseline` to the last first-parent commit preceding commissioning and `test_signing_key_file` to the hex Ed25519 seed. The production config instead sets the matching `test_verify_key_file` and a `trust` object with `audience`, `repository_id`, `workflow_ref`, `workflow_sha`, and `actor_ids`.

The sample Docker hooks read `SAFARHUB_RUNTIME_CONFIG`. That JSON file names the `environment` (`test` or `prod`) and includes a `services` object. Configure `SAFARHUB_RELEASE_NETWORK` and `SAFARHUB_RELEASE_SECRETS_DIR` on each dedicated host. Backend APIs and PostgreSQL must join the named isolated backend network; only the admin UI also joins its dedicated outbound network for OIDC discovery and token exchange. Register `/auth/oidc/callback` as the redirect path.

```json
{
  "environment": "test",
  "services": {
    "ta-raw-ingest": {
      "image_repository": "ghcr.io/your-organization/ta-raw-ingest",
      "project": "ta-test-raw-ingest",
      "compose_file": "/opt/safarhub/hooks/compose.raw-ingest.yml",
      "app_service": "raw-api",
      "migrator_service": "raw-migrator",
      "migration_heads_command": ["alembic", "-c", "ta-raw-ingest/alembic.ini", "heads"],
      "migration_command": ["alembic", "-c", "ta-raw-ingest/alembic.ini", "upgrade"],
      "smoke_command": ["python", "-c", "from safarhub_contracts.internal_http import post, secret; assert post('http://127.0.0.1:8080', '/allowed', {'ids': []}, secret('catalog_token')) == {'ids': []}"],
      "evidence_dir": "/config/approved-evidence"
    },
    "ta-admin": {
      "image_repository": "ghcr.io/your-organization/ta-admin",
      "project": "ta-test-admin",
      "compose_file": "/opt/safarhub/hooks/compose.admin.yml",
      "app_service": "admin-api",
      "migrator_service": "admin-migrator",
      "migration_heads_command": ["python", "-m", "safarhub_admin.migrate", "--head"],
      "migration_command": ["python", "-m", "safarhub_admin.migrate"],
      "smoke_command": ["python", "-c", "from urllib.request import urlopen; assert urlopen('http://127.0.0.1:8088/readyz', timeout=3).status == 200"],
      "test_host_smoke_command": ["/opt/safarhub/test-smoke/admin-browser"],
      "test_host_smoke_timeout_seconds": 600,
      "evidence_dir": "/config/approved-evidence"
    }
  }
}
```

Use the same admin image, Compose, migration, and standard smoke fields in the separate production runtime config with `environment: "prod"`, a distinct `ta-prod-admin` Compose project, production network and secret directory, and production-owned evidence. Omit the test-only `test_host_smoke_command` and timeout there. Never point both environments at one Docker engine project, database, signing key, OIDC client, or receipt key.

### Admin host prerequisites and operation

The protected `test` workflow runs `make admin-check` before publication and publishes `ta-admin:sha-<commit>` with the same source revision, source tree, and contracts hash labels as raw-ingest. The workflow checks for `ta-infrastructure/scripts/release/compose.admin.yml` in the selected first-parent commit; historical raw-only commits keep their original checks and raw image publication and skip admin work. The production candidate CI also gates admin checks when the adapter marker exists. The release hook resolves the published tag to its OCI digest, verifies those labels, and asks the image for exactly one migration head before any migration or switch. Admin migrations require the explicit head supplied by the receipt; local `python -m safarhub_admin.migrate` without arguments remains supported.

Copy `ta-infrastructure/scripts/release/compose.admin.yml` into each host's configured hooks directory as `compose.admin.yml`. Provision, separately for test and production:

- A host engine and pre-created isolated backend network that reaches that environment's database and owner APIs, plus Compose's dedicated outbound `admin_frontend` network for the HTTPS identity provider. Allow outbound DNS and HTTPS to the configured issuer. Set `ADMIN_DB_HOST` and owner API URLs to resolvable endpoints on the backend network.
- A TLS reverse proxy with MFA-protected OIDC, a registered HTTPS `https://<host>/auth/oidc/callback` redirect URI, the accepted MFA assurance claim in `ADMIN_OIDC_ACCEPTED_ACR`, and an operator-managed `ADMIN_TRUSTED_PROXY_IPS` value for the proxy's actual source address. Compose publishes the app only on `127.0.0.1:${ADMIN_HOST_PORT:-8088}`; do not expose port 8088 directly. Keep forwarded headers enabled only behind this trusted proxy. Set `ADMIN_DEV_LOGIN=0` (the adapter pins it) and provision no local/dev login for hosted use. Follow [hosted OIDC](../../ta-admin/README.md#hosted-oidc), [first hosted operator bootstrap](../../ta-admin/README.md#provision-the-first-hosted-operator), and [trusted proxy and callback log handling](../../ta-admin/README.md#hosted-oidc); the proxy must suppress URI/query logging for `/auth/oidc/callback`.
- Distinct read-only host secret files: `admin_app`, `admin_migrator`, `postgres_admin`, `admin_operator_password`, `admin_signing_key`, `admin_internal_token`, and `admin_oidc_client_secret`. The API receives only `admin_app`, signing, internal, and OIDC secrets. The one-shot migrator receives only `postgres_admin`, `admin_app`, `admin_migrator`, and `admin_operator_password`. The signing key must pair with the `admin_public_key` provisioned to each owner API that verifies admin requests (raw, catalog, booking, and release, as applicable). Provision that key through each owner host's service configuration. Catalog must also mount the same `admin_internal_token` used by the admin API for replay authorization. The existing raw-ingest hook does not declare `admin_public_key`, so an operator must extend the dedicated raw host service mount before enabling admin-to-raw calls; raw-only deployments do not acquire a new mandatory secret.
- A dedicated DB with tested backup and restore, compatible owner API versions, and release-control configured with `ta-admin` in both its agent `services` registry and the admin API's `RELEASE_ADMIN_SERVICES` allowlist when release status is intended. Add `ta-admin` to the test and production agent `services` objects with the repository URL, numeric repository ID, and host hooks directory; set the test entry's `test_baseline` and `test_signing_key_file`, and the production entry's matching `test_verify_key_file`. Set the admin container allowlist to include `ta-admin` (for example, `ta-raw-ingest,ta-admin`). Record the approved launch evidence required by production preflight before dispatch.

For `ta-admin`, set the test service's `test_baseline` to the protected `test` first-parent commit immediately before the commit that introduced `ta-infrastructure/scripts/release/compose.admin.yml`; that marker-introducing commit then becomes the first admin-tested commit. Do not reuse a raw-only service's older baseline, which would try to reconcile commits that predate the admin image. Provision `/opt/safarhub/test-smoke/admin-browser` and its browser/runtime dependencies inside the release-controller agent container or its configured hooks mount, then list the absolute executable argv in the agent's read-only runtime config. That trusted config and command must exist before reconciliation. Mount the scoped synthetic identity credentials read-only for the smoke executable to read from files; do not place credential contents in argv, environment variables, source control, workflow secrets, or logs. The release hook runs the executable only after confirming the exact candidate digest is healthy and after the standard container smoke. It receives `SAFARHUB_TEST_IMAGE_DIGEST`, `SAFARHUB_TEST_COMMIT_SHA`, `SAFARHUB_TEST_TREE_SHA`, and `SAFARHUB_TEST_MIGRATION_REVISION` as authoritative environment values; it must run a browser against the test TLS URL, verify MFA OIDC login and a scoped owner page/read, and return nonzero on any mismatch. The child environment contains only fixed runtime basics and those non-secret evidence values, and its stdout/stderr are discarded. Execution is bounded to at most 900 seconds. A missing, malformed, timed-out, or failing command leaves the receipt marked failed and restores the prior approved test digest where available.

Schedule `reconcile-test ta-admin` only after the test service config and external smoke are provisioned. A signed test receipt is generated only from the hook's returned passed result after migration, digest health, standard smoke, and this host-owned browser smoke all succeed. Transfer that signed receipt to the separate production host using the existing receipt export/import flow; production verifies it with the per-service test verify key before candidate creation. Before production dispatch, perform and record backup/restore and acceptance evidence, verify same-image promotion and source authorization, and approve the candidate ID through the existing production OIDC workflow. The host migrates and switches under the service lock. If health or smoke fails after switch, the hook returns to the previous approved digest where one exists, otherwise it stops the app. For a manual recovery, select a previously approved `ta-admin` candidate and dispatch the existing `rollback` operation; do not edit Compose to a mutable tag. Verify readiness, login, and owner status after either operation.

The repository cannot verify hosted OIDC, TLS, branch protection, GHCR publication, external backend networking, receipt signing, test/prod migrations, backups, or rollback until operators provision and exercise those separate systems. This packaging adds no workflow dispatch, image publish, provider call, or hosted migration.

## Reconciliation and approval

- Schedule `reconcile-test ta-raw-ingest` on the test host. Reconcile even when no GitHub job notification arrives. The `missing_trigger` status identifies the commit to backfill. Issue `request-backfill ta-raw-ingest <commit-sha>` with a test-only credential with Actions write permission, then let the same scheduled reconciliation verify the completed run. The backfill workflow checks the commit against protected `test` first-parent history before publishing. [GitHub workflow runs API](https://docs.github.com/en/rest/actions/workflow-runs)
- `export-receipts ta-raw-ingest` writes signed JSON. Transfer that export to a production-owned import directory and run `import-receipts /imports/receipts.json`. Production verifies signatures with the per-service test public key. The private signing key remains on the test host.
- Schedule `candidate ta-raw-ingest` on the production host. It emits the immutable candidate ID after the current protected `main` commit passes CI and a successful receipt for the same tree exists. The candidate expires 72 hours after that receipt. A production operator approves the exact ID using the release-control dispatch.
- Before dispatch, record host-approved launch evidence in `<evidence_dir>/<candidate_id>.json` with `candidate_id`, `image_digest`, `contract_hash`, `migration_revision`, `valid_until` (an ISO timestamp with UTC offset), and `verified`. The `verified` object maps `source_authorization`, `contract_compatibility`, `expand_migration`, `restore_drill`, `environment_isolation`, and `acceptance_scenarios` to their approved evidence references.
- Run `serve` behind the production TLS proxy. The production host audits the actor, run, candidate, digest, migration and result in `production.sqlite3`. Scrape `/metrics` on the private interface for release audit and failure counters. A failed readiness or smoke after switch rolls back under the service lock to the last approved digest if available. An operator can also dispatch a separate `rollback` to a previously approved candidate.

The local tests exercise signed receipts, rejection and replay handling, locking, rollback and the restore wrapper. Hosted branch protection, GHCR publishing, receipt transfer, service-specific pilot evidence and point-in-time restore require provisioned infrastructure and host credentials.
