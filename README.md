# mca-intake-pipeline

Funding Intake Copilot: an intake pipeline for MCA (merchant cash advance) applications.
Emails and other sources become cases in PostgreSQL; a code filter and a Claude agent decide
what each email is, through the rules of our API; plain code exports finished cases to Drive,
HubSpot and Sheets, and every outgoing email waits for a human's approval.
How it is built: [docs/architecture.md](docs/architecture.md).

## Requirements

- Python 3.11+
- Docker with Compose v2.24+ (PostgreSQL 16 and the full stack run in containers)
- For `make check` and `make secrets`: [pipx](https://pipx.pypa.io) (runs semgrep) and
  [gitleaks](https://github.com/gitleaks/gitleaks)

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
make install          # installs the package with dev tools and the pre-commit hooks
cp .env.example .env  # then fill in the keys; .env is git-ignored
make keys             # prints API_KEY_FILTER, API_KEY_AGENT, API_KEY_HUMAN for .env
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

## Calling the API

Every route but `/health` needs the API key of a role, sent as a Bearer token:

```bash
export API_KEY_HUMAN=<the human key from .env>
curl -H "Authorization: Bearer $API_KEY_HUMAN" "localhost:8000/inbound/new"
```

There are three roles, each with its own key in `.env`: `filter` (the code filter), `agent`
(the intake agent) and `human` (a person). A missing or unknown key gives 401, a role without
the right for a route 403. The role of the key is the author of a decision or a flag; request
bodies name no author. Which role may call which route is in
[docs/architecture.md](docs/architecture.md), "API keys and roles". In Python, use
`intake_api_client(base_url, api_key)` from `mca_intake.adapters`.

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
make check   # lint, mypy, architecture rules, pytest with coverage
```

Database tests use a separate database, `mca_intake_test` by default (`TEST_DATABASE_URL`),
which is created if missing and wiped on every run. Without a reachable PostgreSQL they are
skipped locally; CI sets `REQUIRE_DB=1`, so there they fail instead.

## Project layout

```
src/mca_intake/
  config.py       settings from the environment and .env, including the API keys
  domain.py       types dictionary: statuses, decisions, roles, event types and payloads
  core/           intake logic: code filter, agent tools
  adapters/       Source interface, InboundItem, FolderSource; source and service adapters
  db/             SQLAlchemy models and sessions
  services/       the intake rules: emails, cases, decisions, flags and events, without HTTP
  api/            FastAPI app: /health, API keys per role, and thin routers over the services
                  for emails, cases, decisions and flags
packs/            domain packs: mca/ and construction/ (configuration, not core code)
migrations/       Alembic migrations
tests/            pytest tests; fixtures/ holds the exam emails per case
scripts/          CI helper scripts (lane ownership check)
semgrep-rules/    the project's semgrep rules, each with its test file
.github/          CI workflows, PR template, lanes.toml (lanes and the paths they own)
```

## Contributing

How a step goes from proposal to merge, what is allowed and what is forbidden:
[CONTRIBUTING.md](CONTRIBUTING.md). Rules for Claude and other agents: [CLAUDE.md](CLAUDE.md).
