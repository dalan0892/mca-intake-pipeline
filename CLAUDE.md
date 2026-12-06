# CLAUDE.md

Guidance for Claude Code in this repository.

## What this project is

Funding Intake Copilot: an intake pipeline for MCA (merchant cash advance) funding applications.
A broker's application arrives with PDFs, by email first and later through other sources
(web form, Drive upload, webhook, local folder); the pipeline turns it into a case, checks
that the package is complete and consistent, and either syncs it to the CRM or drafts a
follow-up email that a human approves before it is sent.

The skeleton is in place: package layout, settings, PostgreSQL schema with Alembic, FastAPI
`/health` and docker-compose. Stage 2 (API and schema) is in progress. The architecture below
is the target; build it stage by stage.

## Layout

```
src/mca_intake/
  config.py       Settings (pydantic-settings) from env and .env; get_settings()
  errors.py       project exceptions: IntakeError and its subclasses
  core/           intake logic: filter, agent tools (empty until stage 3)
  adapters/       base.py: Source protocol, InboundItem, Attachment; adapters go here
  db/             models.py (all tables), session.py (get_engine, get_sessionmaker)
  api/            app.py (create_app() for tests), deps.py (get_session), inbound.py
                  (POST /inbound with dedup, GET /inbound/new, GET /inbound/{id}), cases.py
                  (GET /inbound/{id}/candidates, GET /cases?company=), decisions.py
                  (POST /inbound/{id}/decision, POST /flags)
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
  by `References`. There is no `steps` table: the step engine was dropped (D11).

## Architecture

Decided on 6 December 2026 (`docs/decisions.md` D11–D17); it replaces the earlier plan of our
own step engine. Build it stage by stage (`docs/roadmap.md`).

```
Source (folder of .eml, later Gmail) -> code filter -> duplicate / noise: straight to the DB, no LLM
                                           |
                                           +-> the rest (+ candidate case) -> agent -> tools -> FastAPI -> Postgres
confidence < 0.8 or a flag -> a human                     export code (outbox) <-+
                                    Drive, HubSpot, Sheets, summary, approved emails
```

- **The rules live in the API.** Dedup by Message-ID, the References lookup, file dedup by
  `case_id + sha256`, the open-case check (a closed case gives 409). A repeated call never
  creates anything twice. Neither the agent nor any client writes to the database directly.
- **Code filter first.** It decides on its own only duplicates (Message-ID) and noise
  (auto-replies by headers such as `Auto-Submitted`, `X-Autoreply`, `Precedence`). A thread
  or References match gives only a candidate case.
- **The agent decides the rest.** Anthropic SDK tool runner, one email per run, `max_turns`,
  a fixed model, only our tools: `list_new_emails`, `get_email`, `find_case`,
  `record_decision`, `flag_for_review`, thin wrappers over the API called from code. With a
  candidate case it confirms the company is the same (a broker can send a new company into
  an old thread); if not, or below ~0.8 confidence, it raises a flag and the email stays out
  of the case. It has no tool that sends anything out. It starts in shadow mode, and every
  decision of the filter and the agent goes to `events`.
- **Export is plain code.** A small outbox with retries of transient errors (1 / 5 / 30 min),
  idempotent: Drive, HubSpot, Sheets and the summary by `case_id`, emails a human approved
  by `outbox.id`.
- **Exam.** The intake cases run as evals in CI (cases 1, 2, 8 first).
- **MCP later.** An MCP server over the same API for other clients (Claude Desktop, Copilot,
  a summary agent). The intake agent does not use it.

### Ingest

- **Source as an adapter.** The core knows one interface, `Source`, with `fetch_new()`. A
  folder of `.eml` files comes first (tests and evals), Gmail next; a web form, Drive upload
  or webhook later. Nothing outside an adapter may depend on a specific source.
- **Normalized input.** Each adapter turns its native event into an `InboundItem`:
  `source`, `external_id`, `thread_key`, `sender`, `body`, `attachments`, `received_at`.
- **Dedup.** By the `Message-ID` header (one email can reach two mailboxes) and by
  `(source, external_id)`; attachments by content hash per case.
- **Case linking.** A case can have several threads and one thread several cases
  (`case_threads`). Replies are found by `References`, including the Message-ID of our own
  sent emails (`outbox.message_id_header`). Sender alone never links. Flags for a human go
  to `case_flags`: a hard flag blocks anything going out for its case, a soft one blocks
  follow-up requests.
- **Classification by the service, not by filters.** The Gmail account is dedicated to
  intake (no Gmail filter or `intake` label); the service sets the labels `processed`,
  `ignored` and `needs-review` itself.

Later stages (not built yet): PDF parsing with pdfplumber (scans to Claude), classification
and extraction by JSON schema with `page` and `source_text`, package checks in code.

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

- `docs/roadmap.md`: the build stages and their status. D discusses every stage from 2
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
- Before a merge, wait for the CodeRabbit review and work through every comment: fix what is
  right, answer the rest on its thread with the reason, and tell D briefly what was fixed and
  what was not. A PR is merged once the review of the step is done, CI is green and every
  CodeRabbit comment is handled. The design of a step before its code still needs D's "yes".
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
   example `IntakeError` → `TransientError`, `PermanentError`, `ValidationFailed`). The
   export outbox retries only `TransientError`. Never `except Exception: pass`; catch the narrowest
   type, and re-raise with `raise ... from err`.
6. **Logging.** Structured logs: `structlog` with an event name and key-value fields
   (`case_id`, `source`), added with the filter and agent in stage 3; until then stdlib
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
