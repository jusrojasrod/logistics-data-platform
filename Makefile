SHELL := /bin/bash
COMPOSE := docker compose
DBT ?= dbt
SCALE ?= demo
# Uid con el que escribe Airflow: el del entorno, si no el de .env (sin include, que
# interpretaría mal los secretos con $ o #) y, si no hay ninguno, 50000.
AIRFLOW_UID ?= $(or $(shell grep -m1 '^AIRFLOW_UID=' .env 2>/dev/null | cut -d= -f2),50000)

.DEFAULT_GOAL := help

.PHONY: help up up-bi up-streaming api down reset ps logs archive-dir backup-dir db-grants lint format test test-integration dbt-parse dbt-build data export-superset import-superset clean

help: ## Muestra esta ayuda
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

up: ## Levanta el perfil core (postgres, mongo, airflow)
	$(COMPOSE) up -d --wait

up-bi: ## Levanta core + BI (superset, redis)
	$(COMPOSE) -f docker-compose.yml -f docker-compose.bi.yml up -d --wait

up-streaming: ## Levanta core + streaming (redpanda)
	$(COMPOSE) -f docker-compose.yml -f docker-compose.streaming.yml up -d --wait

api: ## Levanta solo el mock TMS API en 127.0.0.1:$NEXORA_API_PORT
	$(COMPOSE) up -d --wait mock-api

down: ## Detiene los servicios sin borrar volúmenes
	$(COMPOSE) down

reset: ## Detiene y borra volúmenes (pierde datos locales)
	$(COMPOSE) down -v

ps: ## Estado de los servicios
	$(COMPOSE) ps

logs: ## Logs del servicio indicado: make logs SERVICE=airflow-scheduler
	$(COMPOSE) logs -f $(SERVICE)

lint: ## Análisis estático
	ruff check src tests scripts
	black --check src tests scripts
	pre-commit run sqlfluff-lint --all-files

format: ## Formatea el código
	ruff check --fix src tests scripts
	black src tests scripts

test: ## Pruebas unitarias
	pytest -q

test-integration: ## Pruebas de integración contra la base local
	NEXORA_INTEGRATION=1 pytest -q tests/integration

dbt-parse: ## Valida el proyecto dbt
	$(DBT) parse --project-dir dbt --profiles-dir dbt

dbt-build: ## Construye y prueba los modelos dbt
	$(DBT) build --project-dir dbt --profiles-dir dbt

archive-dir: ## Crea data/archive con dueño $(AIRFLOW_UID):0 y modo 775 (Airflow escribe ahí)
	mkdir -p data/archive
	docker run --rm --user 0:0 -v "$(CURDIR)/data/archive:/archive" postgres:16.4-alpine sh -c 'chown $(AIRFLOW_UID):0 /archive && chmod 775 /archive'

backup-dir: ## Crea data/backups con dueño $(AIRFLOW_UID):0 y modo 700 (Airflow escribe ahí los respaldos)
	mkdir -p data/backups
	docker run --rm --user 0:0 -v "$(CURDIR)/data/backups:/backups" postgres:16.4-alpine sh -c 'chown $(AIRFLOW_UID):0 /backups && chmod 700 /backups'

db-grants: ## Otorga a etl_writer SELECT sobre core, marts y meta, le pasa los objetos de dbt, crea archive_restore, el rol backup_reader y la base nexora_restore_check (idempotente)
	docker exec -i nexora-postgres psql -U nexora -d nexora -v ON_ERROR_STOP=1 < infra/postgres/init/05_grants.sql

data: ## Genera datos sintéticos en data/<SCALE>: make data SCALE=demo|local|benchmark
	bash scripts/generate_data.sh --scale $(SCALE) --out data/$(SCALE)

export-superset: ## Exporta dashboards de Superset a YAML
	bash scripts/export_superset.sh

import-superset: ## Importa en Superset los dashboards versionados en YAML
	bash scripts/import_superset.sh

clean: ## Limpia artefactos locales
	rm -rf .pytest_cache .ruff_cache htmlcov .coverage dbt/target dbt/logs data/tmp
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
