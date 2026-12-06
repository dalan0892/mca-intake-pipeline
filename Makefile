.PHONY: install lint format typecheck test check up down logs db migrate migration

install:
	pip install -e ".[dev]"
	pre-commit install

lint:
	ruff check .
	ruff format --check .

format:
	ruff check --fix .
	ruff format .

typecheck:
	mypy

# Database tests need PostgreSQL: `make db` starts it in Docker.
test:
	pytest --cov=mca_intake --cov=exam --cov-report=term-missing

check: lint typecheck test

# Whole stack: PostgreSQL, migrations, API on http://localhost:8000
up:
	docker compose up -d --build --wait

down:
	docker compose down

logs:
	docker compose logs -f

# PostgreSQL only, for local development and tests
db:
	docker compose up -d --wait db

# Apply migrations to DATABASE_URL
migrate:
	alembic upgrade head

# New migration from model changes: make migration name=add_something
migration:
	@test -n "$(name)" || { echo 'usage: make migration name=add_something'; exit 1; }
	alembic revision --autogenerate -m "$(name)"
