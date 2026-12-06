# mca-intake-pipeline

MCA application intake: Gmail and other sources to Drive, Claude extraction, HubSpot and Sheets.

## Requirements

- Python 3.11+
- Docker with Compose v2.24+ (PostgreSQL 16 and the full stack run in containers)

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
make install          # installs the package with dev tools and the pre-commit hooks
cp .env.example .env  # then fill in the keys; .env is git-ignored
```

## Run

```bash
make up                         # PostgreSQL, migrations, then the API, in Docker
curl localhost:8000/health      # {"status":"ok","database":"ok",...}
make logs                       # follow the logs
make down                       # stop; the database volume is kept
```

`make up` runs three services: `db` (PostgreSQL 16), `migrate` (`alembic upgrade head`, then
exits) and `api` (FastAPI on port 8000), which starts only after the migrations succeed.

## Database

The schema lives in `src/mca_intake/db/models.py` and is changed only through Alembic
migrations in `migrations/versions/`.

```bash
make db                          # PostgreSQL only, for working on the host
make migrate                     # apply migrations to DATABASE_URL
make migration name=add_x        # generate a migration from model changes; review it by hand
```

## Tests

```bash
make db      # tests need PostgreSQL
make check   # lint, mypy, pytest
```

Database tests use a separate database, `mca_intake_test` by default (`TEST_DATABASE_URL`),
which is created if missing and wiped on every run. Without a reachable PostgreSQL they are
skipped locally; CI sets `REQUIRE_DB=1`, so there they fail instead.

## Project layout

```
src/mca_intake/
  config.py       settings from the environment and .env
  core/           intake logic: code filter, agent tools (stage 3+)
  adapters/       Source interface and InboundItem; source and service adapters
  db/             SQLAlchemy models and sessions
  api/            FastAPI app (/health)
packs/            domain packs: mca/ and construction/ (configuration, not core code)
migrations/       Alembic migrations
tests/            pytest tests
.github/          CI workflow and PR template
```

## Contributing

Branches, pull requests, checks and secrets are described in
[CONTRIBUTING.md](CONTRIBUTING.md).
