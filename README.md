# mca-intake-pipeline

Funding Intake Copilot: an intake pipeline for MCA (merchant cash advance) applications.
Emails and other sources become cases in PostgreSQL; a code filter and an agent decide what
each email is, through the rules of our API; plain code exports finished cases to Drive,
HubSpot and Sheets, and every outgoing email waits for a human's approval.

## How an email flows

```
Source (folder of .eml, Gmail) -> code filter -> duplicate / noise: recorded, no LLM
                                     |
                                     +-> the rest (+ candidate case) -> agent -> tools -> FastAPI -> Postgres
confidence < 0.8 or a flag -> a human                      export code (outbox) <-+
                                     Drive, HubSpot, Sheets, summary, approved emails
```

What is built and what is target design: [docs/architecture.md](docs/architecture.md).

## Requirements

- Python 3.11+
- Docker with Compose v2.24+ (PostgreSQL 16 and the full stack run in containers)
- For `make check` and `make secrets`: [pipx](https://pipx.pypa.io) (runs semgrep) and
  [gitleaks](https://github.com/gitleaks/gitleaks)

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
make install          # the package with dev tools and the pre-commit hooks
cp .env.example .env  # .env is git-ignored
make keys             # prints API_KEY_FILTER, API_KEY_AGENT, API_KEY_HUMAN for .env
make up               # PostgreSQL, migrations, then the API on :8000, in Docker
curl localhost:8000/health
make down             # stop; the database volume is kept
```

`make up` runs `db` (PostgreSQL 16), `migrate` (`alembic upgrade head`, then exits) and `api`
(FastAPI on port 8000, with the `blobs` volume), which starts only after the migrations
succeed. `make logs` follows the logs.

## Calling the API

Every route but `/health` needs the API key of a role (`filter`, `agent`, `human`) as a
Bearer token:

```bash
export API_KEY_HUMAN=...   # the human key from .env
curl -H "Authorization: Bearer $API_KEY_HUMAN" "localhost:8000/inbound/new"
```

A missing or unknown key gives 401, a role without the right for a route 403. Which role may
call which route: [docs/architecture.md](docs/architecture.md), "API keys and roles". In
Python, use `intake_api_client(base_url, api_key)` from `mca_intake.adapters`.

## Tests

```bash
make db      # tests need PostgreSQL
make check   # lint, mypy, architecture rules, pytest with coverage
```

Database tests use a separate database, `mca_intake_test` by default (`TEST_DATABASE_URL`),
created if missing and wiped on every run.

## Working on it

The rules, the commands and how a change goes from spec to merge: [AGENTS.md](AGENTS.md).
