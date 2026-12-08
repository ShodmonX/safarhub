# Similar Projects — Comparative Research (checked 2026-11-18)

## What was reviewed
Public repository and official project information only, not deployed-source code audits. The comparison is **architectural inspiration**, not proof of production security/scalability. None of these open-source products should be assumed legally authorized to harvest third-party Telegram groups.

| Project | Publicly documented approach | Useful pattern | Gap vs Taxi Aggregator |
|---|---|---|---|
| [LibreTaxi](https://github.com/ro31337/libretaxi), [site](https://libretaxi.org/) | Open source, Telegram-based rideshare marketplace / Craigslist-like taxi matching | Bot-first UX, low adoption friction, driver/passenger communication | Not a ready-made evidence-based parser+dedup/route-policy engine; different product intent |
| [Compañero Bot](https://github.com/kopytovskiy/companero-bot) | Telegram bot for ridesharing: passenger submits location, destination, date/time; driver receives and accepts requests; privacy and ratings discussed | Future `PassengerRequest`, `MatchProposal`, safety/privacy-aware matching | Its request/accept flow is future phase; MVP aggregates authorized *driver ads*, often with ambiguous identity/time |
| [Telegram official developer terms](https://core.telegram.org/api/terms) | Privacy obligations and use restrictions on Telegram API data | Formal source authorization boundary | Product cannot treat collection as unlimited just because API connectivity works |
| [RabbitMQ Reliability Guide](https://www.rabbitmq.com/docs/reliability) | Consumer ack, publisher confirm, retry handling | Event-driven reliable pipelines with outbox/inbox | Reliability not automatic from adding broker |
| [GitHub Actions environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) | Environment secrets and deployment protection conditional on plan/repo visibility | Approval-gated delivery | Private repo paid-tier restrictions require fallback release controller |
| [Alembic docs](https://alembic.sqlalchemy.org/en/latest/branches.html) | Independent revision graph / branches | Schema-per-service and separate migration histories | Must design owner boundaries and compatibility independently |

## Lessons applied
1. Bot is a distribution interface, not the source of truth; the trip domain survives changing Telegram UI.
2. A marketplace journey/acceptance workflow can be added **later** without distorting advertisement ingestion in MVP.
3. Drivers and contacts are distinct: the original Telegram sender is an untrusted advertisement source, not proof of trip existence.
4. Message parsing and human-confirmed offers must remain separate to prevent false facts.
5. Inter-service RabbitMQ reliability needs transactional database patterns (outbox/inbox), not only `durable=true`.
6. Production approval and secret gating must be designed for **actual** GitHub plan, not guessed availability.
7. Telegram platform terms have precedence over hypothetical technical feasibility; provenance and permissions are first-class architecture components.

## Reuse and licensing
Do not copy third-party AGPL project source into proprietary service without appropriate license analysis. Research uses public README/site features and architecture lessons, not their code. Validate every external component license before implementation.

## Gaps in existing sources
The comparison does not establish any reference platform as a complete solution to OCR/LLM extraction, content licensing, evidence graph, independent Docker/RabbitMQ architecture, no-hardcode geo, or safe route-policy-missing publication. These are domain-specific requirements defined in this documentation.
