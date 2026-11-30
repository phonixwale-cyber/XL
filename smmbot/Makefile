# SMM reseller bot — common tasks. Run from this directory.
COMPOSE ?= docker compose
TEST_COMPOSE ?= docker compose -f docker-compose.test.yml

.PHONY: help up down restart logs ps build migrate backup restore smoke probe test test-local lint typecheck check

help:
	@echo "make up         - build and start everything (bot, postgres, redis, backup)"
	@echo "make down       - stop everything (data volumes are kept)"
	@echo "make restart    - restart the bot container"
	@echo "make logs       - follow bot logs"
	@echo "make ps         - container status / health"
	@echo "make migrate    - apply database migrations (also runs automatically on start)"
	@echo "make backup     - take a database backup now (into ./backups)"
	@echo "make restore FILE=backups/smmbot-YYYYmmdd-HHMMSS.sql.gz - restore a backup"
	@echo "make smoke      - read-only live check of every key/endpoint (PASS/FAIL table)"
	@echo "make probe      - inspect the live smmfree API (fields, types, categories)"
	@echo "make test       - lint + type-check + full test suite in containers"
	@echo "make test-local - same, using a local virtualenv, Postgres and Redis"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

restart:
	$(COMPOSE) restart bot

logs:
	$(COMPOSE) logs -f --tail=200 bot

ps:
	$(COMPOSE) ps

build:
	$(COMPOSE) build

migrate:
	$(COMPOSE) run --rm bot alembic upgrade head

backup:
	$(COMPOSE) run --rm backup once

restore:
	@test -n "$(FILE)" || (echo "Usage: make restore FILE=backups/smmbot-....sql.gz" && exit 1)
	@test -f "$(FILE)" || (echo "File $(FILE) not found" && exit 1)
	@echo "Restoring $(FILE) — the bot is stopped during the restore."
	$(COMPOSE) stop bot
	gunzip -c "$(FILE)" | $(COMPOSE) exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
	$(COMPOSE) start bot

smoke:
	$(COMPOSE) run --rm bot python -m scripts.smoke_test

probe:
	$(COMPOSE) run --rm --user root -v "$(CURDIR)/tests/fixtures:/app/tests/fixtures" bot python -m scripts.probe_provider

test:
	$(TEST_COMPOSE) up --build --abort-on-container-exit --exit-code-from tests tests
	$(TEST_COMPOSE) down -v

lint:
	ruff check app scripts tests && ruff format --check app scripts tests

typecheck:
	mypy app scripts

test-local: lint typecheck
	pytest --cov=app --cov-report=term

check: test-local
