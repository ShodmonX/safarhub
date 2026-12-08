# Local admin panel

The admin panel supports a local development password flow and a hosted OIDC authorization-code flow. Both use PostgreSQL-backed operators and server-side sessions. Hosted login accepts only provisioned issuer/subject pairs and requires a recent MFA `acr` claim.

## Start and sign in

From the repository root, start the stack with:

```sh
make admin-up
```

Open [http://127.0.0.1:8088](http://127.0.0.1:8088). The dev username is `operator`. Bootstrap creates an idempotent password secret in `.secrets/dev/admin_operator_password` inside Docker; read it directly when signing in with:

```sh
make admin-password
```

That command prints only the generated password to the terminal. Build and startup logs do not print it. Keep the terminal private.

Use an isolated project name and alternate loopback port when another SafarHub stack is running:

```sh
ADMIN_COMPOSE_PROJECT_NAME=safarhub-admin-review ADMIN_HOST_PORT=18088 make admin-up
```

Then open `http://127.0.0.1:18088`. `admin-up` starts raw and catalog APIs with `--no-recreate` so existing containers and any Telegram/OpenRouter overlays are left alone. The panel reads scoped queues and service health from owner APIs. Metrics that are not measured are labeled unavailable; the dashboard does not substitute sample counts.

## Stop

```sh
make admin-down
```

This stops only `admin-api` and preserves the database and its volume for the next start. Use the same `ADMIN_COMPOSE_PROJECT_NAME` value used by `admin-up` when you chose a custom project name. The normal root `make down` and `docker compose down -v` workflows are not part of admin stop; the latter deletes volumes.

## Checks

```sh
SAFARHUB_ENV=test make admin-check
```

This target always uses the isolated `test` environment and `safarhub-admin-check-test` Compose project, even when `SAFARHUB_ENV` is unset. It rejects conflicting `SAFARHUB_ENV`, `COMPOSE_PROJECT_NAME`, or `ADMIN_COMPOSE_PROJECT_NAME` overrides. It never runs the migration integration tests against dev data.

An optional pytest selector can be passed with `ADMIN_TEST_ARGS`, for example `make admin-check ADMIN_TEST_ARGS='tests/test_app.py -k logout'`.

`make admin-browser-check` runs the browser smoke in a pinned Playwright container. It covers login, period and review filters, case detail, canonical preview, consent preview/apply, revoke, keyboard focus, and logout using a synthetic in-process owner fixture. Owner database integration remains covered by `make admin-check`.

`make admin-load-smoke` seeds and removes 10,000 synthetic catalog rows in the isolated admin-check test database while running 5 fixture ingests/s and 20 catalog searches/s for 10 seconds. It reports measured p50/p95/max search latency. Use `make admin-load-smoke LOAD_SECONDS=1800` for the full 30-minute target. It authorizes only fixture evidence IDs with a local callback, so the measurement excludes raw API/network authorization and is not a production SLO result.

`make restore-smoke` is pinned to the test environment and `safarhub-admin-check-test` Compose project. The drill creates and drops only two temporary fixture databases, replays a separate newer erasure journal, and checks the publication predicate in SQL against a synthetic pre-erasure row. That SQL models the raw gate; it does not invoke the raw owner gate function on the restored clone. Signed owner gate and API behavior are separately exercised by the Docker admin HTTP tests. The drill does not reset or remove the Compose database volume.

To invoke the database drill directly after preparing the isolated admin-check stack:

```sh
SAFARHUB_ENV=test docker compose -p safarhub-admin-check-test -f compose.yml exec -T postgres sh < ta-infrastructure/scripts/restore_local.sh
```

### Safe development cutover

The shared dev panel uses the existing `safarhub-dev` Compose project. Preserve its PostgreSQL/RabbitMQ volumes, Telegram session volume, project name, current `SAFARHUB_AI_ENABLED` value, Telegram overlay and (when enabled) OpenRouter overlay. Raw/catalog services bind mount module source, so keep an immutable source checkout that matches the previous image IDs for rollback. The admin overlay adds `admin_internal_token` to `catalog-api` and `admin-api`; `raw-api` uses the separate admin public key.

Before validation, explicitly export `SAFARHUB_AI_ENABLED=1` if the running `safarhub-dev` project uses `compose.openrouter.yml`, or `SAFARHUB_AI_ENABLED=0` if AI is intentionally disabled. A value passed to an earlier one-off command is not retained in a new shell. Keep this same explicit value and the resulting `OWNER_FILES` through shared startup and rollback; if you open a new shell, export the same value and rebuild `OWNER_FILES` before continuing. Then validate the merged configuration without printing interpolated values, and record the prior raw/catalog image IDs and compatible source checkout before changing containers:

```sh
export SAFARHUB_ENV=dev COMPOSE_PROJECT_NAME=safarhub-dev
# Set this explicitly to match the running project: 1 when compose.openrouter.yml is active, otherwise 0.
export SAFARHUB_AI_ENABLED=1
OWNER_FILES="-f compose.yml -f compose.telegram.yml -f compose.admin.yml"
if [ "$SAFARHUB_AI_ENABLED" = 1 ]; then OWNER_FILES="$OWNER_FILES -f compose.openrouter.yml"; fi
docker compose -p "$COMPOSE_PROJECT_NAME" $OWNER_FILES config -q
docker compose -p "$COMPOSE_PROJECT_NAME" $OWNER_FILES config --services
RAW_CONTAINER="$(docker compose -p "$COMPOSE_PROJECT_NAME" $OWNER_FILES ps -a -q raw-api)"
CATALOG_CONTAINER="$(docker compose -p "$COMPOSE_PROJECT_NAME" $OWNER_FILES ps -a -q catalog-api)"
if [ -n "$RAW_CONTAINER" ]; then docker inspect -f '{{.Image}}' "$RAW_CONTAINER" > /tmp/safarhub-previous-raw-image-id; fi
if [ -n "$CATALOG_CONTAINER" ]; then docker inspect -f '{{.Image}}' "$CATALOG_CONTAINER" > /tmp/safarhub-previous-catalog-image-id; fi
```

If the separate `safarhub-admin-dev` panel is running on port 8088, capture its image ID and stop only its `admin-api` before shared startup. Skip this when it is already stopped; do not start a second admin project. After cutover approval, run the shared APIs and panel first:

```sh
OLD_ADMIN_CONTAINER="$(docker compose -p safarhub-admin-dev -f compose.yml -f compose.admin.yml ps -a -q admin-api)"
if [ -n "$OLD_ADMIN_CONTAINER" ]; then
  docker inspect -f '{{.Image}}' "$OLD_ADMIN_CONTAINER" > /tmp/safarhub-previous-admin-image-id
  if [ -n "$(docker compose -p safarhub-admin-dev -f compose.yml -f compose.admin.yml ps -q admin-api)" ]; then
    docker compose -p safarhub-admin-dev -f compose.yml -f compose.admin.yml stop admin-api
  fi
fi
COMPOSE_PROJECT_NAME=safarhub-dev make admin-shared-up SAFARHUB_ENV=dev SAFARHUB_AI_ENABLED="$SAFARHUB_AI_ENABLED"
curl -fsS http://127.0.0.1:8088/readyz
```

`admin-shared-up` keeps the Telegram service and session volume untouched while preparing owner infrastructure, migrating booking/admin schemas, refreshing raw/catalog/booking, and starting admin. It uses `--no-deps` after `prepare` so the rollout does not recreate or restart PostgreSQL/RabbitMQ. Start or refresh Telegram only after the panel and owner APIs are healthy by running `COMPOSE_PROJECT_NAME=safarhub-dev make admin-telegram-up SAFARHUB_ENV=dev SAFARHUB_AI_ENABLED="$SAFARHUB_AI_ENABLED"`. That target checks the four core services first and only recreates `telegram-userbot`; if it exits, the owner panel remains available.

For rollback, stop the shared admin endpoint to free 8088 and restart the former container. Restore raw/catalog from the recorded image IDs using the saved compatible source checkout for bind mounts. Retag captured IDs before composing an override if the mutable local image tags now refer to the new build. Keep the existing volumes and additive schema migrations. Do not use `down`, `down -v`, or delete the Telegram session volume.

```sh
docker compose -p safarhub-dev $OWNER_FILES stop admin-api
docker compose -p safarhub-admin-dev -f compose.yml -f compose.admin.yml start admin-api
```

Local acceptance does not publish an image to GHCR, deploy to an external test host, or obtain hosted receipts. It also does not send Telegram messages, replay live updates, invoke OpenRouter, exercise production OIDC/TLS, or run a real booking adapter; those integrations need their separately provisioned systems and approvals.

Development login is accepted only when both `SAFARHUB_ENV=dev` and `ADMIN_DEV_LOGIN=1` are set. The automated test fixture is isolated and is the only non-dev environment that allows its fake password repository.

## Hosted OIDC

Configure the deployment with these settings. `ADMIN_OIDC_CLIENT_SECRET_FILE` must point to a mounted file under `/run/secrets`; the client secret is read only by the callback and is never put in a cookie, session, or log.

For Docker deployments, layer `compose.admin.oidc.yml` after `compose.admin.yml`. Set `ADMIN_OIDC_CLIENT_SECRET_SOURCE` to the mounted secret file path on the deployment host; the overlay mounts it read-only at `/run/secrets/admin_oidc_client_secret`. Keep the secret value out of environment variables and `.env` files.

For release status, configure `RELEASE_ADMIN_URL` to the authenticated host-side release status ingress and set `RELEASE_ADMIN_SERVICES` to a comma-separated allowlist (for example `ta-catalog,ta-raw-ingest`) for operators with a global release grant. Scoped service grants use their explicit service IDs. The host release controller must load the matching admin public key with `admin_public_key_file`, keep its state directory and production credentials host-side, and set its trusted `workflow_url`. Do not expose the host gate directly to browsers.

```text
SAFARHUB_ENV=prod
ADMIN_DEV_LOGIN=0
ADMIN_OIDC_ISSUER=https://id.example.org/tenant
ADMIN_OIDC_CLIENT_ID=safarhub-admin
ADMIN_OIDC_CLIENT_SECRET_FILE=/run/secrets/admin_oidc_client_secret
ADMIN_OIDC_REDIRECT_URI=https://admin.example.org/auth/oidc/callback
ADMIN_OIDC_ACCEPTED_ACR=urn:example:loa:2
ADMIN_PROXY_HEADERS=1
ADMIN_TRUSTED_PROXY_IPS=127.0.0.1
```

Register the exact redirect URI in the identity provider, including `/auth/oidc/callback`. The provider must support the OIDC `client_secret_post` token endpoint authentication method. Serve the app behind a TLS terminator. Preserve the public `Host` header, set `X-Forwarded-Proto: https`, and connect from an address in `ADMIN_TRUSTED_PROXY_IPS`; do not trust forwarded headers from public clients. Reject wildcard proxy trust. Disable request URI/query logging for `/auth/oidc/callback` at the reverse proxy. Uvicorn access logging is disabled so callback codes and states are not written by the app server. Hosted session, CSRF, and OIDC flow cookies are Secure, SameSite=Lax, and the session/flow cookies are HttpOnly.

Set `ADMIN_OIDC_ACCEPTED_ACR` to the exact space-separated `acr` values that your provider emits only after MFA. In the IdP, map the tenant's phishing-resistant or second-factor authentication policy to those ACR values, and ensure it issues `auth_time`. The app requires `exp`, `iat`, `iss`, `sub`, `aud`, matching `nonce`, accepted `acr`, and `auth_time` no older than five minutes. Provider role/group claims are ignored. Discovery issuer equality, JWKS signature, RS256 algorithm, client audience, PKCE, nonce, one-use state, and browser binding are checked. Incomplete configuration or missing evidence denies hosted login.

For loopback-only local provider development, `ADMIN_OIDC_ALLOW_HTTP=1` permits `http://localhost`, `127.0.0.1`, or `[::1]` for the issuer and redirect, and only while `SAFARHUB_ENV=dev`. Hosted environments always require HTTPS. Automated tests use generated local signing keys and an in-process fake issuer; they do not read hosted provider credentials.

### Provision the first hosted operator

Run this once as `admin_migrator` using the deployment's normal migration-secret mechanism. Use the provider's exact issuer and immutable `sub` value. The insert creates the operator and first global `ACCESS_ADMIN` grant in one transaction; use exactly `test` or `prod` for hosted deployments.

```sql
BEGIN;
INSERT INTO admin.operators (username, password_hash, active, scope, issuer, subject)
VALUES ('initial-admin', 'disabled$oidc-only', TRUE, ARRAY[]::text[],
        'https://id.example.org/tenant', 'provider-subject-123');
INSERT INTO admin.role_grants
    (username, role, environment, scope_type, scope_id, granted_by)
VALUES ('initial-admin', 'ACCESS_ADMIN', 'prod', 'global', '*', 'bootstrap');
INSERT INTO admin.operator_environments (username, environment, provisioned_by)
VALUES ('initial-admin', 'prod', 'bootstrap');
COMMIT;
```

Once set, issuer/subject cannot be changed. Create further identities through the controlled provisioning process, then manage grants in the panel. `ACCESS_ADMIN` may grant/revoke roles only inside its own environment and managed owner scopes, and cannot modify its own grants. Every mutation requires `If-Match` with the current quoted version, a bounded `reason_code`, a CSRF token, and an `Idempotency-Key`; it and its redacted audit record commit together.

The versioned API is under `/api/admin/v1`:

- `GET /api/admin/v1/me` returns the current operator version and grants.
- `GET /access` and `GET /api/admin/v1/access` list operators and grants limited to the actor's environment and assignable scope. The listed version is the target's environment-membership version. `POST /api/admin/v1/access/{username}` accepts `action` (`grant`, `revoke`, `disable`, or explicit `enable`), `reason_code`, and `role`, `scope_type`, `scope_id`, plus the session `csrf_token` form field. Supply the current version in `If-Match` and a unique `Idempotency-Key` header. An operator must already have an environment-membership row; a global administrator can grant the first role only after that environment membership is provisioned. Disable retains the membership and grants with `active=false`; only a separate enable mutation reactivates it.
- `GET /audit` and `GET /api/admin/v1/audit` expose redacted events through a security-definer reader. The runtime role cannot select, update, delete, or truncate the append-only audit table.

The shared grant contract is `Grant(role, environment, scope_type, scope_id)` in `safarhub_admin.grants`. Roles are `SOURCE_ADMIN`, `ROUTE_EDITOR`, `REVIEWER`, `BOOKING_SUPPORT`, `OPS`, `RELEASE_APPROVER`, `AUDITOR`, and `ACCESS_ADMIN`. Scope types are `source`, `route`, `service`, and explicit `global` (`scope_id='*'`). An owner-scoped grant never crosses environments. The one-time `002_identity_grants` migration seeds the local operator's development grants additively; rerunning migrations does not recreate revoked grants.
