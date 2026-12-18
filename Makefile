.PHONY: install lint typecheck typecheck-frontend test test-all private-preflight dev dev-all api worker admin docker-up docker-build docker-down docker-purge-local backup prod-check clean

# ── Dependencies ──────────────────
install:
	pip install -r requirements.txt
	pip install -r requirements-dev.txt

# ── Quality ───────────────────────
lint:
	ruff check .

typecheck:
	mypy apps core domain services --explicit-package-bases --ignore-missing-imports

test:
	pytest tests/unit -v --tb=short --timeout=60

test-all:
	pytest tests/ -v --tb=short --timeout=120

# Read-only gate for the private single-user configuration. It does not start
# services, mutate the database, or call the provider unless explicitly asked
# through the script's --require-live-provider option.
private-preflight:
	python scripts/private_single_user_preflight.py

# ── Local Development ─────────────
# Keep heavy jobs out of the API event loop. Run `make scheduler` separately
# when periodic syncs are needed during local development.
dev:
	DISABLE_SCHEDULER_IN_API=1 uvicorn apps.api.app:app --reload --host 0.0.0.0 --port 8000 --timeout-keep-alive 75

api:
	DISABLE_SCHEDULER_IN_API=1 uvicorn apps.api.app:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75

api-no-scheduler:
	DISABLE_SCHEDULER_IN_API=1 uvicorn apps.api.app:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75

scheduler:
	python -m apps.scheduler

admin:
	uvicorn apps.admin.app:admin_app --host 0.0.0.0 --port 8001

worker:
	python -m apps.worker

# ── Run All Dev Servers ───────────
dev-all:
	@powershell -ExecutionPolicy Bypass -File run.ps1

# ── Docker ────────────────────────
docker-up:
	docker compose up --build -d

docker-build:
	docker compose build

docker-down:
	docker compose down

# Destructive by design: require a literal confirmation token so routine
# shutdown cannot remove PostgreSQL/Redis volumes by accident.
docker-purge-local:
	@test "$(CONFIRM)" = "DELETE_LOCAL_VOLUMES" || (echo "Refusing to remove volumes. Re-run with CONFIRM=DELETE_LOCAL_VOLUMES"; exit 2)
	docker compose down -v

docker-logs:
	docker compose logs -f

docker-prod:
	docker stack deploy -c docker-compose.yml -c docker-compose.production.yml market

# ── Database ──────────────────────
backup:
	python scripts/backup_postgres.py

backup-list:
	python scripts/backup_postgres.py --list

restore:
	python scripts/backup_postgres.py --restore $(file)

migrate:
	python scripts/run_private_migrations.py --confirm-private-migration

# Migrations here are hand-written (raw SQL, hypertables, IF NOT EXISTS), so
# Base.metadata cannot reproduce the schema and --autogenerate would propose
# dropping live tables (DB-04/DB-14). This creates an empty revision to fill in.
migrate-new:
	alembic revision -m "$(name)"

# Advisory only: prints the metadata-vs-database diff for manual review.
# Never apply its output blindly.
migrate-diff:
	alembic check || true

# ── Production check ──────────────
prod-check:
	ENV=production python -c "from core.config import settings; settings.validate_production()"

# ── Cleanup ───────────────────────
clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .ruff_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	rm -rf .mypy_cache .coverage coverage.xml

# ── Help ──────────────────────────
help:
	@echo "Usage: make <target>"
	@echo ""
	@echo "Development:"
	@echo "  install      Install all dependencies"
	@echo "  lint         Run ruff linter"
	@echo "  typecheck    Run mypy type checker"
	@echo "  test         Run unit tests"
	@echo "  private-preflight  Check private single-user configuration (read-only)"
	@echo "  dev          Start API with hot reload"
	@echo "  dev-all      Start backend + frontend together"
	@echo "  api          Start API server"
	@echo ""
	@echo "Docker:"
	@echo "  docker-up    Build and start all services"
	@echo "  docker-down  Stop services without removing volumes"
	@echo "  docker-purge-local  Remove local volumes (requires explicit CONFIRM)"
	@echo ""
	@echo "Database:"
	@echo "  backup       Create PostgreSQL backup"
	@echo "  migrate      Run pending migrations"
	@echo ""
	@echo "Production:"
	@echo "  prod-check   Validate production configuration"
