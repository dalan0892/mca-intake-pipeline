.PHONY: install keys lint format typecheck rules secrets test diff-cover check up down logs db migrate migration

# semgrep and gitleaks are not Python dependencies of the project: semgrep runs through pipx
# in its own environment, gitleaks is a single binary (https://github.com/gitleaks/gitleaks).
SEMGREP_VERSION := 1.188.0
SEMGREP ?= pipx run --spec semgrep==$(SEMGREP_VERSION) semgrep
GITLEAKS ?= gitleaks

install:
	pip install -e ".[dev]"
	pre-commit install

# A new API key for each role, printed for .env; nothing is written to a file.
keys:
	@python -c 'import secrets; [print(f"API_KEY_{role}={secrets.token_urlsafe(32)}") for role in ("FILTER", "AGENT", "HUMAN")]'

lint:
	ruff check .
	ruff format --check .

format:
	ruff check --fix .
	ruff format .

typecheck:
	mypy

# Architecture rules: import boundaries, duplicated code, the project's semgrep rules and
# their own tests.
rules:
	lint-imports
	pylint --disable=all --enable=duplicate-code src/mca_intake
	$(SEMGREP) scan --config semgrep-rules/ --error --metrics=off --quiet src scripts packs migrations
	$(SEMGREP) --test --metrics=off semgrep-rules/

# Secrets in the whole git history and in the working tree.
secrets:
	$(GITLEAKS) git --config .gitleaks.toml --redact --ignore-gitleaks-allow .
	$(GITLEAKS) dir --config .gitleaks-dir.toml --redact --ignore-gitleaks-allow .

# Database tests need PostgreSQL: `make db` starts it in Docker. Total coverage below 90%
# fails (pyproject.toml, [tool.coverage.report]).
test:
	pytest --cov=mca_intake --cov=exam --cov-report=term-missing --cov-report=xml

# Coverage of the lines this branch changes, after `make test`: below 90% fails.
diff-cover:
	diff-cover coverage.xml --compare-branch=origin/main --fail-under=90

check: lint typecheck rules test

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
