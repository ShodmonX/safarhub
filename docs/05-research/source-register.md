# Sources, Freshness & Research Notes

Checked 2026-11-18 (URLs are external official/project pages; availability may change).

| ID | Source | Used for | Status |
|---|---|---|---|
| SRC-01 | https://github.com/ro31337/libretaxi | Telegram rideshare marketplace UX | Official public repository |
| SRC-02 | https://libretaxi.org/ | LibreTaxi Telegram-based model and AGPL notice | Project site |
| SRC-03 | https://github.com/kopytovskiy/companero-bot | Bot passenger request/matching concept | Official public repository |
| SRC-04 | https://www.rabbitmq.com/docs/reliability | Ack, confirm, recovery semantics | Official vendor docs |
| SRC-05 | https://www.rabbitmq.com/docs/confirms | Publisher confirms and consumer acknowledgments | Official vendor docs |
| SRC-06 | https://www.rabbitmq.com/docs/quorum-queues | HA durable quorum queue requirements | Official vendor docs |
| SRC-07 | https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments | GitHub environment reviewer availability | Official GitHub docs |
| SRC-08 | https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches | Private repo branch protection | Official GitHub docs |
| SRC-09 | https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow | Manual workflow_dispatch | Official GitHub docs |
| SRC-10 | https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows | reusable workflow and secret semantics | Official GitHub docs |
| SRC-11 | https://docs.github.com/en/actions/reference/security/secure-use | Actions SHA pinning, secrets, PR attack surfaces | Official GitHub docs |
| SRC-12 | https://docs.docker.com/compose/how-tos/use-secrets | Docker Compose secret file mechanics | Official Docker docs |
| SRC-13 | https://alembic.sqlalchemy.org/en/latest/branches.html | Migration branch heads | Official Alembic docs |
| SRC-14 | https://alembic.sqlalchemy.org/en/latest/cookbook.html | Separate version migration strategies | Official Alembic docs |
| SRC-15 | https://core.telegram.org/api/terms | API and privacy terms | Official Telegram terms |
| SRC-16 | https://telegram.org/tos/content-licensing | Telegram scraping and AI data rights | Official Telegram terms; **critical** |
| SRC-17 | https://telegram.org/tos/bot-developers | Bot data collection/platform compliance | Official Telegram terms |
| SRC-18 | https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations | Build provenance / OCI artifact digest | Official GitHub docs |

## Research boundaries
- No third-party code has been copied; open-source projects used for comparison only.
- No current cloud-host or GitHub repository changes were executed.
- Neither Telegram group permissions nor user-specific GitHub subscription/environment entitlements were verified; both are preflight action items.
- Model/parser vendor APIs, exact dependency versions and server sizing should be separately verified during implementation, because their behavior and support can change.
