.PHONY: setup models up down logs migrate test eval bench backup restore

UV ?= $(HOME)/.local/bin/uv
PYTHON ?= backend/.venv/bin/python
PYTEST ?= backend/.venv/bin/pytest
ALEMBIC ?= backend/.venv/bin/alembic

setup:
	@echo "==> Setting up Evidence OS backend (Python 3.12) and frontend"
	cd backend && $(UV) venv --python 3.12 .venv && $(UV) pip install --python .venv/bin/python -e ".[dev]"
	cd frontend && npm install

models:
	@echo "==> Pulling local Ollama models (OLLAMA_NO_CLOUD=1)"
	OLLAMA_NO_CLOUD=1 ./scripts/pull_models.sh

up:
	@echo "==> Starting Evidence OS stack via Docker Compose"
	DOCKER_BUILDKIT=0 docker compose -f deploy/docker-compose.yml up -d --build

down:
	docker compose -f deploy/docker-compose.yml down

logs:
	docker compose -f deploy/docker-compose.yml logs -f

migrate:
	cd backend && $(ALEMBIC) upgrade head

test:
	cd backend && $(PYTEST) -v
	cd frontend && npm run typecheck && npm run test

eval:
	$(PYTHON) eval/runners/run_eval.py

bench:
	$(PYTHON) eval/runners/run_bench.py

backup:
	./scripts/backup.sh

restore:
	./scripts/restore.sh $(BACKUP_FILE)

