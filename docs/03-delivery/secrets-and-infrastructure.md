# Secrets, Servers, Networks & Runtime Configuration

## Three environment isolation
| Property | dev | test | prod |
|---|---|---|---|
| Runtime | Developer laptop Docker Compose | Test server Compose | Production server Compose |
| Data | Synthetic sanitized | Synthetic or explicitly authorized | Authorized operational |
| PostgreSQL | isolated DB/schema | isolated DB/roles | isolated DB/roles/PITR |
| RabbitMQ | dev vhost | test vhost, separate credentials | prod vhost, separate credentials |
| Telegram listener | mock/replay or consented dev | dedicated non-prod session / test chat | authorized prod session/source |
| Search bot | dev token | test token | prod token |
| Secrets | local encrypted store / gitignored files | GitHub test secrets | release-control GitHub prod secrets |
| Deployment | local compose | test branch auto | approved digest only |

## Secret hierarchy
- User preference: all sensitive **CI/deployment source values** stored in GitHub Secrets. Use GitHub environment secrets when available for test, and production secrets in **restricted release-control** repo (or native protected prod environment if entitlement supports it).
- Public/non-sensitive settings in GitHub Variables/config checked into repo, with explicit environment overrides. Avoid putting every ordinary config value into GitHub Secrets unnecessarily.
- Runtime secret delivery: GitHub Actions supplies only to trusted release job; encrypted transport via SSH/short-lived agent; files `0600` under root-owned host path, mounted to containers as Docker Compose secrets (`/run/secrets/...`). Never copy secret into image or write into repository `.env`.
- On VPS root has access to runtime secrets; this is a trust boundary, not end-to-end secrecy. Limit deploy user `sudo` narrowly to service-specific allowlisted script and network.
- Application uses file-based secrets or `_FILE` convention; avoid echoing values, `set -x`, debug logs, `/proc`-visible envs when feasible.
- Telegram session files are credentials; separate session per environment, encrypt at rest, strict file ACLs, limit authorization, revoke on compromise.
- Rotate secrets via deployment and regression plan, audit access, define expiration. Never reveal internal GitHub Secrets in job logs.

## Reference Compose architecture (illustrative)
```yaml
# Infrastructure project (one per env)
services:
  rabbitmq:
    image: rabbitmq:4-management
    networks: [backend]
    volumes: [rabbit_data:/var/lib/rabbitmq]
    # management port binds only to localhost/VPN, not public network
  postgres:
    image: postgres:17
    networks: [backend]
    volumes: [postgres_data:/var/lib/postgresql/data]
    # production: tune, backup/PITR, authentication and version pinning needed
networks:
  backend:
    name: ta-test-backend
volumes:
  rabbit_data: {}
  postgres_data: {}
```
Images/versions illustrative, **not pinned production digests**. In prod external DB can live outside Compose; document connection and restart policy separately.

```yaml
# Example service Compose project
services:
  trip-core:
    image: ghcr.io/example/ta-trip-core@sha256:REPLACE_WITH_APPROVED_DIGEST
    restart: unless-stopped
    networks: [backend]
    secrets: [trip_db_password]
    read_only: true
    tmpfs: [/tmp]
    healthcheck:
      test: ["CMD", "python", "-c", "import socket; socket.gethostbyname('rabbitmq')"]
      interval: 30s
      timeout: 5s
      retries: 3
networks:
  backend:
    external: true
    name: ta-test-backend
secrets:
  trip_db_password:
    file: /srv/ta/test/secrets/trip_db_password
```
Healthcheck above only tests DNS and is **not** readiness; replace with application-level health+dependencies before launch.

## Security baseline
Firewall inbound only HTTPS/bot webhook if needed, SSH via trusted network/VPN, no public RabbitMQ/PG/Redis/admin dashboards. TLS for external/internal sensitive links, role-based credentials, image signature/digest, vulnerability scans, host automatic patching. CPU/memory caps per worker; log rotation; filesystem volume backups verified.
