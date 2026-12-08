.PHONY: bootstrap prepare up check demo booking-demo restore-smoke down telegram-login telegram-up telegram-down admin-up admin-shared-up admin-telegram-up admin-down admin-check admin-browser-check admin-load-smoke admin-password

override ADMIN_CHECK_PROJECT := safarhub-admin-check-test
override ADMIN_CHECK_ENV_INPUT := $(if $(filter environment command line,$(origin SAFARHUB_ENV)),$(SAFARHUB_ENV))
override ADMIN_CHECK_COMPOSE_INPUT := $(if $(filter environment command line,$(origin COMPOSE_PROJECT_NAME)),$(COMPOSE_PROJECT_NAME))
override ADMIN_CHECK_ADMIN_PROJECT_INPUT := $(if $(filter environment command line,$(origin ADMIN_COMPOSE_PROJECT_NAME)),$(ADMIN_COMPOSE_PROJECT_NAME))
override RESTORE_PROJECT := safarhub-admin-check-test
override RESTORE_ENV_INPUT := $(if $(filter environment command line,$(origin SAFARHUB_ENV)),$(SAFARHUB_ENV))
override RESTORE_COMPOSE_INPUT := $(if $(filter environment command line,$(origin COMPOSE_PROJECT_NAME)),$(COMPOSE_PROJECT_NAME))

ifneq ($(filter admin-check,$(MAKECMDGOALS)),)
ifneq ($(ADMIN_CHECK_ENV_INPUT),)
ifneq ($(ADMIN_CHECK_ENV_INPUT),test)
$(error admin-check is test-only; set SAFARHUB_ENV=test or leave it unset)
endif
endif
ifneq ($(ADMIN_CHECK_COMPOSE_INPUT),)
ifneq ($(ADMIN_CHECK_COMPOSE_INPUT),$(ADMIN_CHECK_PROJECT))
$(error admin-check uses COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT); remove the conflicting override)
endif
endif
ifneq ($(ADMIN_CHECK_ADMIN_PROJECT_INPUT),)
ifneq ($(ADMIN_CHECK_ADMIN_PROJECT_INPUT),$(ADMIN_CHECK_PROJECT))
$(error admin-check uses ADMIN_COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT); remove the conflicting override)
endif
endif
endif

ifneq ($(filter restore-smoke,$(MAKECMDGOALS)),)
ifneq ($(RESTORE_ENV_INPUT),)
ifneq ($(RESTORE_ENV_INPUT),test)
$(error restore-smoke is test-only; set SAFARHUB_ENV=test or leave it unset)
endif
endif
ifneq ($(RESTORE_COMPOSE_INPUT),)
ifneq ($(RESTORE_COMPOSE_INPUT),$(RESTORE_PROJECT))
$(error restore-smoke uses COMPOSE_PROJECT_NAME=$(RESTORE_PROJECT); remove the conflicting override)
endif
endif
endif

ADMIN_COMPOSE_PROJECT_NAME ?= safarhub-admin-$(if $(SAFARHUB_ENV),$(SAFARHUB_ENV),dev)
ADMIN_SHARED_COMPOSE = -f compose.yml -f compose.telegram.yml $(if $(filter 1,$(SAFARHUB_AI_ENABLED)),-f compose.openrouter.yml) -f compose.admin.yml

bootstrap:
	umask 077; mkdir -p .secrets
	docker compose build tools
	docker compose run --rm --no-deps --user "$$(id -u):$$(id -g)" bootstrap

prepare: bootstrap
	docker compose up --detach --wait postgres rabbitmq
	docker compose run --rm --no-deps setup
	docker compose run --rm --no-deps migrate
	docker compose run --rm --no-deps catalog-migrate

up: prepare
	docker compose up --detach --wait --no-deps --force-recreate raw-api catalog-api

check: prepare
	docker compose -f compose.yml -f compose.check.yml up --detach --wait --no-deps --force-recreate raw-api catalog-api
	docker compose run --rm --no-deps tools python -m pytest -p no:cacheprovider -q tests ta-contracts/tests ta-raw-ingest/tests ta-catalog/tests ta-telegram-listener/tests ta-booking/tests ta-release-control/tests

demo: up
	docker compose run --rm --no-deps raw-worker seed-demo
	docker compose run --rm --no-deps synthetic-source
	docker compose run --rm --no-deps raw-worker
	docker compose run --rm --no-deps tools python -m safarhub_catalog.probe A B

booking-demo: prepare
	docker compose run --rm --no-deps booking-migrate
	docker compose run --rm --no-deps booking demo

restore-smoke: export SAFARHUB_ENV = test
restore-smoke: export COMPOSE_PROJECT_NAME = $(RESTORE_PROJECT)
restore-smoke: prepare
	docker compose -p $(RESTORE_PROJECT) exec -T postgres sh < ta-infrastructure/scripts/restore_local.sh

down:
	docker compose down

telegram-login: bootstrap
	docker compose -f compose.yml -f compose.telegram.yml build telegram-userbot
	docker compose -f compose.yml -f compose.telegram.yml run --rm --no-deps telegram-userbot login

telegram-up: prepare
	docker compose -f compose.yml -f compose.telegram.yml $(if $(filter 1,$(SAFARHUB_AI_ENABLED)),-f compose.openrouter.yml) up --build --detach --wait --force-recreate raw-api catalog-api telegram-userbot

# Shared owner startup preserves the Telegram service and session while its APIs are refreshed.
admin-shared-up: export COMPOSE_PROJECT_NAME ?= safarhub-dev
admin-shared-up: prepare
	docker compose $(ADMIN_SHARED_COMPOSE) build admin-api admin-migrate
	docker compose $(ADMIN_SHARED_COMPOSE) run --rm --no-deps booking-migrate
	docker compose $(ADMIN_SHARED_COMPOSE) run --rm --no-deps admin-migrate
	docker compose $(ADMIN_SHARED_COMPOSE) up --build --detach --wait --no-deps --force-recreate raw-api catalog-api booking-api
	docker compose $(ADMIN_SHARED_COMPOSE) up --detach --wait --no-deps admin-api

# Start the listener only after the shared owner APIs and panel are already running.
admin-telegram-up: export COMPOSE_PROJECT_NAME ?= safarhub-dev
admin-telegram-up:
	@if [ "$$(docker compose $(ADMIN_SHARED_COMPOSE) ps --status running -q raw-api catalog-api booking-api admin-api | wc -l)" -ne 4 ]; then echo 'Shared owner services must be running and healthy before starting Telegram'; exit 1; fi
	docker compose $(ADMIN_SHARED_COMPOSE) up --detach --wait --no-recreate raw-api catalog-api booking-api admin-api
	docker compose $(ADMIN_SHARED_COMPOSE) up --build --detach --wait --force-recreate telegram-userbot

telegram-down:
	docker compose -f compose.yml -f compose.telegram.yml stop telegram-userbot catalog-api

admin-up: export COMPOSE_PROJECT_NAME = $(ADMIN_COMPOSE_PROJECT_NAME)
admin-up:
	$(MAKE) prepare
	docker compose -f compose.yml -f compose.admin.yml build admin-api admin-migrate
	docker compose -f compose.yml -f compose.admin.yml up --detach --wait --no-recreate raw-api catalog-api
	docker compose -f compose.yml run --rm --no-deps booking-migrate
	docker compose -f compose.yml -f compose.admin.yml up --detach --wait booking-api
	docker compose -f compose.yml -f compose.admin.yml run --rm --no-deps admin-migrate
	docker compose -f compose.yml -f compose.admin.yml up --detach --wait admin-api

admin-down: export COMPOSE_PROJECT_NAME = $(ADMIN_COMPOSE_PROJECT_NAME)
admin-down:
	docker compose -f compose.yml -f compose.admin.yml stop admin-api

admin-check:
	$(MAKE) SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) prepare
	SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) docker compose -p $(ADMIN_CHECK_PROJECT) -f compose.yml -f compose.check.yml -f compose.admin.yml up --detach --wait --no-deps --force-recreate raw-api catalog-api
	SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) docker compose -p $(ADMIN_CHECK_PROJECT) -f compose.yml run --rm --no-deps booking-migrate
	SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) docker compose -p $(ADMIN_CHECK_PROJECT) -f compose.yml -f compose.admin.yml up --detach --wait --no-deps --force-recreate booking-api
	SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) docker compose -p $(ADMIN_CHECK_PROJECT) -f compose.yml -f compose.admin.yml build admin-api admin-migrate
	SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) docker compose -p $(ADMIN_CHECK_PROJECT) -f compose.yml -f compose.admin.yml run --rm --no-deps admin-migrate
	SAFARHUB_ENV=test COMPOSE_PROJECT_NAME=$(ADMIN_CHECK_PROJECT) docker compose -p $(ADMIN_CHECK_PROJECT) -f compose.yml -f compose.check.yml -f compose.admin.yml run --rm --no-deps admin-tests -q $(ADMIN_TEST_ARGS)

admin-browser-check:
	SAFARHUB_ENV=test docker compose -p safarhub-admin-browser-test -f compose.yml -f compose.admin.yml build admin-browser-tests
	SAFARHUB_ENV=test docker compose -p safarhub-admin-browser-test -f compose.yml -f compose.admin.yml run --rm --no-deps admin-browser-tests

LOAD_SECONDS ?= 10
admin-load-smoke:
	SAFARHUB_ENV=test docker compose -p safarhub-admin-check-test -f compose.yml run --rm --no-deps tools python -m safarhub_catalog.load_smoke --trips 10000 --duration-seconds $(LOAD_SECONDS) --ingest-per-second 5 --search-per-second 20

admin-password: export COMPOSE_PROJECT_NAME = $(ADMIN_COMPOSE_PROJECT_NAME)
admin-password:
	docker compose -f compose.yml -f compose.admin.yml run --rm --no-deps --entrypoint cat admin-migrate /run/secrets/admin_operator_password
