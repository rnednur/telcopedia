.PHONY: help install dev-up dev-viewer dev-down dev-init test test-fast lint fmt typecheck generate bootstrap

# ── Help ─────────────────────────────────────────────────────────────────────
help:
	@echo "Telcopedia — available targets:"
	@echo ""
	@echo "  install      Install Python dependencies"
	@echo "  dev-up       Start local dev stack (Postgres + fake-gcs + wiki viewer)"
	@echo "  dev-viewer   Start wiki viewer only (http://localhost:8080)"
	@echo "  dev-down     Stop local dev stack"
	@echo "  dev-init     Initialize local DB schema + GCS bucket"
	@echo ""
	@echo "  generate     Generate wiki articles for all tables in BQ_DATASET"
	@echo "  bootstrap    Seed the graph from generated wiki articles"
	@echo ""
	@echo "  test         Run all unit tests"
	@echo "  lint         Run ruff linter"
	@echo "  fmt          Run black formatter"
	@echo "  typecheck    Run mypy"

# ── Setup ─────────────────────────────────────────────────────────────────────
install:
	pip install -e ".[dev]"

# ── Local dev stack ───────────────────────────────────────────────────────────
dev-up:
	docker compose up -d postgres gcs wiki-viewer
	@echo "Waiting for Postgres to be ready..."
	@sleep 5
	@echo ""
	@echo "  Postgres:    localhost:5432"
	@echo "  fake-GCS:    http://localhost:4443"
	@echo "  Wiki viewer: http://localhost:8080"

dev-viewer:
	@echo "Starting wiki viewer at http://localhost:8080 ..."
	docker compose up -d gcs wiki-viewer
	@echo "Open http://localhost:8080 in your browser."

dev-down:
	docker compose down

dev-init: dev-up
	python -c "from wiki.generator.gcs_writer import GCSWriter; GCSWriter().ensure_bucket()"
	@echo "Local GCS bucket created."
	@echo "DB schema already applied via docker-compose initdb."

# ── Article generation ────────────────────────────────────────────────────────
generate:
	python -m wiki.generator.run --dataset $(BQ_DATASET)

bootstrap:
	python -m graph.bootstrap

# ── Tests ─────────────────────────────────────────────────────────────────────
test:
	pytest wiki/tests/ graph/tests/ tests/ -v

test-fast:
	pytest wiki/tests/ -v -x

# ── Code quality ──────────────────────────────────────────────────────────────
lint:
	ruff check .

fmt:
	black .

typecheck:
	mypy wiki/ graph/ mcp/ --ignore-missing-imports
