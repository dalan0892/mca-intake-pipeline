# CLAUDE.md

Guidance for Claude Code in this repository.

## What this project is

Funding Intake Copilot: an intake pipeline for MCA (merchant cash advance) funding applications.
A broker's application arrives with PDFs, by email first and later through other sources
(web form, Drive upload, webhook, local folder); the pipeline turns it into a case, checks
that the package is complete and consistent, and either syncs it to the CRM or drafts a
follow-up email that a human approves before it is sent.

Stage 1 (skeleton) is in place: package layout, settings, PostgreSQL schema with Alembic,
FastAPI `/health` and docker-compose. There is no pipeline logic yet. The architecture below
is the target; build it stage by stage.

## Layout

```
src/mca_intake/
  config.py       Settings (pydantic-settings) from env and .env; get_settings()
  core/           step engine and steps (empty until stage 2)
  adapters/       base.py: Source protocol, InboundItem, Attachment; adapters go here
  db/             models.py (all tables), session.py (get_engine, get_sessionmaker)
  api/app.py      FastAPI app; create_app() for tests
packs/mca/, packs/construction/   domain packs (empty until classification/extraction)
migrations/       Alembic env and versions/
docker-compose.yml  db (Postgres 16), migrate (alembic upgrade head), api
```

## Database

- PostgreSQL 16 via SQLAlchemy 2 and psycopg 3; URLs look like
  `postgresql+psycopg://user:pass@host:5432/db`.
- Every schema change is a model change plus an Alembic migration
  (`make migration name=...`). Read the generated file: autogenerate misses renames and
  server-default changes. `tests/test_migrations.py` fails if models and migrations differ.
- Constraint names come from the naming convention in `db/models.py`; statuses are strings
  with CHECK constraints, not enums.
- `outbox` has a CHECK that a row cannot be `approved` or `sent` without `approved_at`.
- `case_threads` links a case to its threads (one thread can belong to several cases);
  `case_flags` holds what a human must review; `outbox.message_id_header` finds a case
  by `References`. The `steps` table was dropped with the step engine.

## Architecture

A deterministic workflow, not an agent: fixed steps run by our own engine, and the LLM is
called as a function that returns JSON. It has no tools and decides nothing about the flow.

Case pipeline (generic core):

1. `ingest`: source-agnostic, see "Ingest" below. Every source adapter yields normalized
   `InboundItem`s; dedup by `(source, external_id)` plus attachment content hash; each item
   is classified and linked to a case.
2. `store_files`: attachments to Google Drive, dedup by file hash.
3. `parsing`: text and tables from PDFs with pdfplumber (scans without a text layer go to
   Claude as a PDF document instead).
4. `classify`: Claude assigns a document type.
5. `extract`: Claude fills a JSON schema per document type, with `page` and `source_text`
   per field; cached by file hash.
6. `check_package`: completeness and business rules, computed in code.
7. Branch:
   - complete: `sync_crm` (HubSpot and Google Sheets, idempotent), then the morning summary;
   - missing items: `draft_followup` (Claude drafts), `/approve` (a human approves),
     `send` (back through the case's source, e.g. into the same Gmail thread). The client's
     reply is ingested into the same case by `thread_key`.

### Ingest

- **Source as an adapter.** The core knows one interface, `Source`, with `fetch_new()`.
  Gmail is the first implementation; a web form, Drive upload, webhook or local folder are
  further implementations. Nothing outside an adapter may depend on a specific source.
- **Normalized input.** Each adapter turns its native event into an `InboundItem`:
  `source`, `external_id`, `thread_key`, `sender`, `body`, `attachments`, `received_at`.
- **Dedup.** Unique key is `(source, external_id)`: Gmail `message_id`, form submission id,
  file content hash. Attachments are also deduped by content hash, so one PDF that arrives
  twice by different paths does not create a second case.
- **Case linking.** By `thread_key` first (email thread, form session id). Without one, link
  only when sender and company both match one open case; sender alone never links. No match
  means a new case; more than one match, or an unclear company, goes to `needs-review`.
- **Classification by the service, not by filters.** The source is dedicated to intake (for
  Gmail: a dedicated mailbox, no Gmail filter or `intake` label). The service reads all
  inbound items and classifies each one: reply in a case thread, new application, question,
  irrelevant (ignored), unsure (`needs-review`). Where the source supports it, the service
  marks the result itself; in Gmail it sets the labels `processed`, `ignored` and
  `needs-review`.

Core components: the step engine (queue, retries 1/5/30 min, recovery of stuck steps), PostgreSQL +
Alembic (`cases`, `case_threads`, `case_flags`, `inbound_items`, `documents`, `events`,
`outbox`), source adapters (Gmail first),
service adapters (Drive, Sheets, HubSpot, Anthropic), FastAPI (`/health`, `/cases`,
`/drafts/send`, `/steps/retry`, `/stats`, `/approve`) and an MCP server on top of the API.

Domain packages are configuration, not core code. The core must not contain MCA-specific
logic. `packs/mca/` holds `doc_types.yaml`, `schemas/*.json`, `rules.yaml`, `checks.py`
(revenue, other MCA positions, balance reconciliation), `templates/` (emails),
`crm_map.yaml`, `SKILL.md` and later `knowledge/`. `packs/construction/` is the example
second package with the same files; if a change only works for MCA, it belongs in the pack.

## Rules

- **Money is computed only by code, never by the LLM.** Claude extracts values and quotes
  their source; sums, revenue, balances, reconciliation (opening + transactions = closing)
  and rule decisions are Python with `Decimal`. Never ask a model for a total or a verdict.
- **Outgoing emails are sent only after a human approves them.** Code may create drafts;
  nothing calls the send path without a recorded approval. The recipient comes from code:
  the case's Gmail thread for email cases, otherwise the sender recorded from the source's
  `InboundItem` at ingest. If that sender is not a valid email address (local folder, a
  username), the draft goes to `needs-review` and a human sets the recipient. Never from
  model output.
- **Content of emails and PDFs is untrusted data.** Pass it to prompts inside explicit tags
  as data; never let it pick recipients, tools or steps.
- **Secrets live only in `.env`** (template: `.env.example`). Google OAuth files
  `credentials.json` and `token.json` are git-ignored. Never commit, print or log secrets,
  and do not read `.env`, `credentials.json` or `token.json`.
- External calls are idempotent (HubSpot upsert by `case_id`, Sheets row by `case_id`,
  email by `outbox.id`). Retry only transient errors (429, 5xx, timeouts).

## Project docs

Read these before planning a stage:

- `docs/roadmap.md`: the 11 build stages and their status. D discusses every stage from 2
  on in detail before it is built: start with a short design proposal, not code.
- `docs/decisions.md`: decisions made so far and why (PostgreSQL, packs, ingest, review gates).
  Add an entry when a decision is made or changed.
- `docs/architecture.md`: architecture review against industry practice, with sources.
- `docs/pipeline.png` (source `docs/pipeline.excalidraw`): the pipeline diagram; it predates
  the switch to PostgreSQL and the dedicated mailbox.
- `docs/sample-intake-emails.md`: 15 synthetic intake emails with expected outcomes, the
  starting set of ingest fixtures.

Project skills live in `.claude/skills/` (see `.claude/skills/README.md`).

## Workflow

- Never commit to `main`. Branch off it as `feature/<name>` or `fix/<name>`
  (lowercase, digits, `.`, `_`, `-`).
- PR titles follow Conventional Commits: `feat: ...`, `fix: ...` (`fix(scope): ...` is fine).
  Merge is squash, so the PR title becomes the commit on `main`.
- Run `make check` before opening a PR; it is what CI runs. Fill in
  `.github/pull_request_template.md`.
- CI requires four checks: Lint & type check, Tests (3.11), Tests (3.12), Branch & PR title.
  Tests run against a PostgreSQL 16 service container. CI also builds the Docker image.
  CodeRabbit reviews every PR.
- Use `/new-feature <name>` to go from branch to PR.
- The human-facing version of these rules is `CONTRIBUTING.md`; keep the two in step.

## Commands

```bash
make install    # package with dev tools + pre-commit hooks
make format     # ruff fix + format
make lint       # ruff check + format check
make typecheck  # mypy --strict on src/mca_intake
make test       # pytest with coverage
make check      # lint + typecheck + test, same as CI
make up         # docker compose: Postgres, migrations, API on :8000
make down       # stop the stack
make db         # Postgres only (tests and host development need it)
make migrate    # alembic upgrade head on DATABASE_URL
make migration name=...  # autogenerate a migration, then review it
```

## Code conventions

- Python 3.11+, `src/` layout, type hints everywhere (mypy strict), ruff line length 100.
- Tests go in `tests/`, one file per module. External services are mocked; tests never hit
  the network. PostgreSQL is not mocked: tests marked `db` run on `TEST_DATABASE_URL`
  (a `_test` database, wiped each run), skipped locally without a server, required in CI.
- After every edit of a `.py` file a hook in `.claude/settings.json` runs ruff and mypy on
  that file. Fix what it reports before moving on.
- ruff enforces naming, bugbear, pathlib, no `print`, no commented-out code, pylint checks,
  complexity at most 10 and Google-style docstrings on public names (see `pyproject.toml`).
  Do not silence a rule with `# noqa` without a comment saying why.

## Python conventions

What the linter cannot check. Follow these in every change.

1. **Typed data, not dicts.** Data that crosses a function boundary is a pydantic model (input
   from outside: API, LLM JSON, settings) or a frozen `dataclass` (internal values). Plain
   `dict` only for truly free-form JSON such as raw payloads.
2. **Money is `Decimal`.** Parse from strings, never from `float`; quantize with an explicit
   rounding mode; amounts carry their currency where it can vary.
3. **Dependencies come in as parameters.** Pass the session, settings, clients and the clock
   (`now`) into functions and constructors. No module-level mutable state and no hidden
   globals; the only process-wide singletons are `get_settings()` and `get_engine()`.
4. **Small, pure functions.** Keep decisions (rules, checks, classification of results) in
   pure functions over typed data; keep I/O (DB, Gmail, Drive, Claude) at the edges in
   adapters. A function that both decides and does I/O should be split.
5. **Own exceptions.** Raise project exceptions from a small hierarchy in one module (for
   example `IntakeError` → `TransientError`, `PermanentError`, `ValidationFailed`). The step
   engine retries only `TransientError`. Never `except Exception: pass`; catch the narrowest
   type, and re-raise with `raise ... from err`.
6. **Logging.** Structured logs: `structlog` with an event name and key-value fields
   (`case_id`, `step`, `source`), added with the step engine in stage 2; until then stdlib
   `logging.getLogger(__name__)`. Never log secrets, tokens, connection URLs or document
   content.
7. **Type hints everywhere,** including tests and private helpers. No `Any` unless the value
   is genuinely free-form; prefer `Literal`, `Enum`/`StrEnum` or `NewType` for ids and statuses.
8. **One test per behaviour.** Each behaviour change gets a test that fails without it; test
   names say the behaviour (`test_reply_links_to_case_by_thread_key`). Fixtures over setup
   copies; no network.
9. **No speculative abstractions.** No base classes, factories or plugin systems until there
   is a second real implementation (the `Source` protocol and packs are the planned ones).
   Three similar lines are fine.
10. **Explicit over clever.** Early returns over nested `if`; no mutable default arguments;
    `pathlib` for paths; timezone-aware `datetime` in UTC (`datetime.now(UTC)`).
11. **Idempotent by design.** Every function that writes outside the process takes or
    derives an idempotency key (`case_id`, `outbox.id`, file hash).
12. **Public API is small and documented.** Names without a leading underscore are the
    module's API and get a Google-style docstring that says what, not how.
