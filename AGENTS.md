# Repository Guidelines

## Agent Model Selection

- Use **GPT-6.2 Sol** for planning, design decisions, and code review.
- Use **GPT-6 Luna** for writing or modifying code and running practical checks such as tests, builds, and runtime verification.
- When a task includes both types of work, use the designated model for each phase.

## Project Structure

- `ta-telegram-listener/` receives authorized Telegram updates via MTProto. `ta-raw-ingest/` handles consent and encrypted evidence. `ta-catalog/` parses and indexes trips. `ta-booking/` owns reservations and verified seat inventory.
- `ta-contracts/` owns versioned event schemas and RabbitMQ topology. `ta-infrastructure/` contains database roles, Docker tooling, and observability. `ta-release-control/` owns release approval and rollback.
- Python packages live under each module’s `src/` directory. Module tests live in `ta-*/tests/`, cross-service tests in `tests/e2e/`, and synthetic data in `fixtures/`. Architecture decisions and delivery procedures live in `docs/`.

## Build, Test, and Development Commands

Run these from the repository root. Build and test inside Docker Compose.

- `make bootstrap` builds the tools image and prepares local secrets.
- `make up` starts PostgreSQL and RabbitMQ, applies migrations, and starts the raw and catalog APIs.
- `make demo` exercises synthetic ingestion and trip search. `make booking-demo` exercises a synthetic reservation.
- `SAFARHUB_ENV=test make check` runs the Docker-backed pytest suite used by CI.
- `make down` stops the local stack and preserves its volumes.

## Coding Style

Use Python 3.12, four-space indentation, `snake_case` for modules and functions, and `PascalCase` for classes. Follow the surrounding code’s formatting. Keep schema changes in the owning module and preserve compatibility for existing event consumers.

## Testing

Name pytest files `test_*.py` and functions `test_<expected_behavior>`. Cover domain behavior in module tests and cross-service flows in `tests/e2e/`. Use synthetic Telegram fixtures and a stub for provider calls. For a focused run, use `SAFARHUB_ENV=test docker compose run --rm --no-deps tools python -m pytest -q ta-catalog/tests` after `SAFARHUB_ENV=test make prepare`. Current CI uses pytest without a numeric coverage threshold.

## Commits and Pull Requests

This checkout starts with an empty Git history. Use short, imperative subjects such as `Validate consent before replay`. For service changes, open `feature/*` PRs against `test`. Summarize the change, link relevant issues, report test results, and call out migration or contract effects. Include screenshots for visible UI changes.

## Local Configuration

Keep `.env`, `.secrets/`, Telegram session files, and real member consent records out of Git. Use `.env.telegram.example` for setup and keep dev and test credentials separate.
