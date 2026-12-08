# CLAUDE.md

The rules for Claude and every other agent working in this repository. They are binding:
follow them exactly, and when a rule here and a habit of yours differ, the rule wins.
`CONTRIBUTING.md` is the same rule set for humans; the two must always agree.

## Rule zero: repository docs describe only the current state

Every document in the repository (`README.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `docs/`, the
README files in folders, `.claude/`, `.github/`) says only:

1. what the project is and how it is built now;
2. what to do: how to run it, how to work on it, how to do a step and a PR;
3. what is allowed, and how;
4. what is forbidden: rules, limits, prohibitions.

Never write history into them: no decision numbers, no dates, no "previously", "replaced",
"superseded", "no longer", "was dropped", no step or stage numbers of the plan, no PR
numbers, no account of why something changed. The plan, the decision log and the work log
are kept by the owner outside the repository. When something changes, rewrite the affected
text so it describes the new state, as if it had always been so.

## What this project is

Funding Intake Copilot: an intake pipeline for MCA (merchant cash advance) funding
applications. A broker or a merchant sends an application with PDFs, by email first and
later through other sources. The pipeline turns each email into a decision (a new case, a
document for an existing case, or noise), keeps every case in PostgreSQL, checks the package,
exports finished cases to Drive, HubSpot and Sheets, and drafts follow-up emails that a
human approves before they are sent.

What exists today: settings, the PostgreSQL schema with Alembic, the FastAPI app with
`/health`, API keys per role, the inbound email API, the file storage of raw emails and
attachments (`/blobs`), the candidate-case lookup, decisions, flags and the case detail,
the `Source` interface with a folder-of-`.eml` adapter, the HTTP client of the intake API, the code
filter, the exam format and fixtures for intake cases 1, 2, 8, 10, 18 and 22 and the filter exam cases in `tests/fixtures/filter/`, docker-compose and CI. Everything else in
`docs/architecture.md` is the target design; build it only through approved steps.

## How it is built

```
Source (folder of .eml, Gmail) -> code filter -> duplicate / noise: recorded, no LLM
                                     |
                                     +-> the rest (+ candidate case) -> agent -> tools -> FastAPI -> Postgres
confidence < 0.8 or a flag -> a human                      export code (outbox) <-+
                                     Drive, HubSpot, Sheets, summary, approved emails
```

- **Sources are adapters.** The core knows one interface, `Source.fetch_new()`, which yields
  `InboundItem`s, and a `SourceReject` (a reason code, no content) for an event that is not a
  valid item. Every `InboundItem` fits the contract of `POST /inbound`. Nothing outside
  `adapters/` depends on a specific source.
- **The rules live in the services behind the API.** Dedup by Message-ID (else by
  `source + external_id`), the raw email file check (a `raw_sha256` whose file is not stored
  gives 422, before the duplicate lookup), the References lookup, file dedup by `case_id + sha256`, the
  open-case check (a closed case gives 409). A repeated call never creates anything twice.
  `services/` holds them as functions over a session with the author of a decision or a flag
  as an explicit `actor`; they raise only project exceptions and never commit. The routers in
  `api/` are only HTTP: parse the request, call a service, commit, answer; one exception
  handler in `api/app.py` turns service errors into 404 / 409 / 422 and rolls the request back.
  Every event is written by `services/events.py` (`record_event`), its type taken from the
  payload's class.
- **Every call to the API names its role with a key.** Each role (`filter`, `agent`,
  `human`) has a static key in `.env` (`API_KEY_FILTER`, `API_KEY_AGENT`, `API_KEY_HUMAN`;
  `make keys` generates them), sent as `Authorization: Bearer <key>`. Every route but
  `/health` needs one: a missing or unknown key gives 401, a role outside the route's rights
  403 (the matrix is in `docs/architecture.md`). The role of the key is the author of a
  decision or a flag: request bodies carry no author, and the agent's confidence threshold
  applies to every link or new case recorded with the agent's key; the agent's noise is
  recorded as a flag for a human.
- **The code filter decides only duplicates and noise** (auto-replies by headers such as
  `Auto-Submitted`, `X-Autoreply`, `Precedence`, `X-Apple-Action: VACATION`, and
  `X-Auto-Response-Suppress` with a subject starting `Automatic reply:`; read receipts,
  `report-type=disposition-notification`). A thread or References match gives only a
  candidate case. It uploads the raw email and every attachment (`PUT /blobs/{sha256}`) before
  `POST /inbound`, so the database never names a missing file. A stored email without a
  decision that comes again unchanged (the same raw sha256 when both have one, else the same
  headers and attachment hashes: a rerun after a crash) is checked for noise like a new one; a
  copy goes to the agent: the headers of a copy never decide for the original.
- **One bad email never stops the intake (quarantine).** A permanent refusal
  (`PermanentError`: a `SourceReject`, or `ApiRejected` for a 409, 413 or 422) sets the email aside
  as `rejected` with a reason code and the run goes on; the filter writes nothing more for it
  (an email the API stored before a later call was refused stays stored as the API left it). A transient
  failure (`TransientError`: `ApiUnavailable` for the network, a timeout, 429 or 5xx) stops the
  run, and so does any other API error (400, 401, 403, 404: configuration or code); the next run
  goes on without creating anything twice. The filter logs one line per email with the outcome
  and ids, never content.
- **The agent (not built yet) decides the rest.** Anthropic SDK tool runner, one email per run, `max_turns`,
  a fixed model, only our tools (`list_new_emails`, `get_email`, `find_case`,
  `record_decision`, `flag_for_review`), which are thin wrappers over the API called from
  code. With a candidate case it confirms the company is the same; if not, or below ~0.8
  confidence, it raises a flag and the email stays out of the case. It runs in shadow mode
  until the owner says otherwise; every decision of the filter and the agent goes to `events`.
- **Export (not built yet) is plain code, no LLM.** An outbox with retries of transient errors (1 / 5 /
  30 min), idempotent by `case_id` (Drive, HubSpot, Sheets, summary) and by `outbox.id`
  (emails a human approved).
- **Exam.** Each intake case has `.eml` fixtures and an `expected.json` with the decisions
  and database changes. Today the tests check the format, that fixtures agree with their
  emails, and the code filter's decisions on the emails of cases 1, 2 and 8; the exam script
  that runs cases through the pipeline is not built yet.
- **MCP** (not built yet) is a separate thin wrapper over the same API for other clients. The intake agent
  does not use it.

Details, tables and data flow: `docs/architecture.md`.

## Layout

```
src/mca_intake/
  config.py       Settings (pydantic-settings) from env and .env, the API keys of the roles;
                  get_settings()
  errors.py       project exceptions: IntakeError and its subclasses (TransientError,
                  PermanentError, ...)
  domain.py       types dictionary: StrEnums of statuses, decisions, roles, flag severities,
                  classifications and event types; the event payload schema (EVENT_PAYLOADS)
  core/           intake logic: filter.py (code filter); agent tools
  adapters/       base.py: Source protocol, InboundItem, SourceReject, Attachment; folder.py:
                  FolderSource; intake_api.py: IntakeApiClient, intake_api_client() (HTTP
                  client of the intake API, with the caller's key), ApiRejected, ApiUnavailable
  db/             models.py (all tables), session.py (get_engine, get_sessionmaker)
  services/       the intake rules, no HTTP: inbound.py (store, list new, read one email),
                  blobs.py (BlobStore: files on disk by sha256 under BLOB_DIR),
                  cases.py (candidates, search by company, case detail), decisions.py
                  (decisions and flags), events.py (record_event); request and answer models
  api/            app.py (create_app(), the service-error handler), auth.py (API keys:
                  current_role, require_role), deps.py (get_session,
                  SessionDep, BlobStoreDep), blobs.py (PUT /blobs/{sha256},
                  GET /blobs/{sha256}), inbound.py (POST /inbound, GET /inbound/new, GET /inbound/{id}),
                  cases.py (GET /inbound/{id}/candidates, GET /cases?company=, GET /cases/{id}),
                  decisions.py (POST /inbound/{id}/decision, POST /flags)
packs/mca/, packs/construction/   domain packs (configuration, not core code)
migrations/       Alembic env and versions/
tests/            pytest; tests/fixtures/ (exam emails per case), tests/exam/ (exam format)
scripts/          check_lane.py (CI lane ownership check)
semgrep-rules/    project semgrep rules, each with a test file of the same name
.github/          workflows (ci.yml; nightly mutation.yml, properties-nightly.yml), lanes.toml,
                  PR template
docker-compose.yml  db (Postgres 16), migrate (alembic upgrade head), api (with the blobs volume)
```

## How a step is done

Work is split into small steps. **One step is one PR.** Roles: the owner (D) sets goals and
approves every spec; the coordinator assigns steps, checks results, merges and brings D only
finished work; a test writer writes the acceptance tests; a lane implements the step.

1. **Breakdown.** Before any code: a short design proposal (what changes, tables and
   interfaces, a list of tests with one test per rule, open questions). After D's "yes" it is
   the step's spec, a contract: build exactly that. A change of scope needs a new "yes".
2. **Branch** off `main`: `feature/<name>` or `fix/<name>` (lowercase, digits, `.`, `_`, `-`).
3. **Build** the spec, touching only your lane's files. In parallel the test writer writes
   the acceptance tests (see below).
4. **Check** with `make db && make check` until green, while the branch holds only your own
   tests. Once the coordinator has merged the `tests/<step>` branch into yours, run only
   `make lint typecheck` and your own test files (`pytest tests/<your files>`), never the
   whole suite. The coordinator runs the full check with the acceptance tests and reports
   failures as "test N (rule N) fails: expected X, got Y".
5. **PR** into `main`: Conventional Commits title, every section of
   `.github/pull_request_template.md` filled in, link to the spec. The coordinator labels
   the PR with one `lane:<name>` label per lane whose files it changes (see "Lanes and file
   ownership").
6. **Coordinator review:** the PR is compared with the spec point by point, an independent
   reviewer reads the diff, CI, coverage and CodeRabbit are checked. If something is off, the
   PR goes back to the lane.
7. **CodeRabbit:** wait for its review and work through every comment: fix what is right,
   answer the rest on its thread with the reason. Tell D briefly what was fixed and what not.
8. **Merge** with squash merge once the coordinator review is passed, CI is green and every
   CodeRabbit comment is handled. A merge needs no separate "yes" from D; the spec does.

`/new-feature <name>` walks through steps 2–5.

### Acceptance tests are written by a separate agent

The approved spec is the only thing the test writer and the implementer share.

- **Test writer:** an isolated agent that writes the step's acceptance tests from the spec
  alone, one or more per numbered rule, only in `tests/`, on a branch `tests/<step>`. It never
  sees the implementer's code. Its tests pass `make lint` before the coordinator merges them,
  so no lint output ever shows their source to the implementer. With the tests it hands in a
  "what is tested" report of at most 30 lines: for each rule of the spec, which tests check
  it and what they check, and what the tests deliberately do not check. The coordinator puts
  the report into the PR description.
- **Implementer:** writes the code from the spec in its lane on `feature/<step>`. It never
  sees the acceptance tests. It may write its own unit tests; they do not count as
  acceptance tests.
- The two never talk directly and never pass code or tests to each other. Only the
  coordinator links them, and only in the form "test N (rule N) fails: expected X, got Y".
- The coordinator runs the acceptance tests on the implementer's branch. A failure is either
  a bug in the code (back to the implementer) or a wrong reading of the spec (back to the
  test writer); if the spec itself is unclear, D clarifies it.
- The `tests/<step>` branch is never opened as its own PR: the coordinator merges it into
  `feature/<step>`, and the step goes into `main` as one PR once everything is green.

If you are given one of these roles, do not look for, read or ask for the other side's
work.

### Definition of done

A step is done only when all of these hold:

- every rule in the spec has an acceptance test from the test writer, and it passes;
  database behaviour is tested on a real PostgreSQL;
- `make check` and all CI checks are green;
- coverage is at least 90% in total and at least 90% on the changed lines (CI checks both);
- every CodeRabbit comment is fixed or answered;
- only files of your lane changed;
- the docs still describe the current state (rule zero).

### Lanes and file ownership

| Lane | Owns |
|---|---|
| API and database | `src/mca_intake/api/`, `src/mca_intake/services/`, `src/mca_intake/db/`, `migrations/`, their tests. Only this lane changes the schema. |
| Email reading | `src/mca_intake/adapters/` and its tests. It does not touch the database. |
| Core | `src/mca_intake/core/` (the code filter, intake logic) and its tests. |
| Exam | `tests/fixtures/`, `tests/exam/`, the exam script. It does not touch application code. |
| Test writer | the acceptance tests of its step in `tests/`, the property tests in `tests/properties/` and the shared factories in `tests/factories.py`. It does not touch application code. |
| Refactor | the coordinator's lane for refactoring steps: application code, migrations and their unit tests; never the acceptance tests in `tests/acceptance/`. |

Shared files (`CLAUDE.md`, `CONTRIBUTING.md`, `README.md`, `docs/`, `packs/`, `pyproject.toml`,
`Makefile`, `.github/`, `.claude/`, `scripts/`, `semgrep-rules/`, `.gitleaks.toml`,
`.pre-commit-config.yaml`, `docker-compose.yml`, `Dockerfile`, `.env.example`, and
`config.py`, `errors.py`, `domain.py` of the package) change only through the coordinator, under the
`shared` lane. If your step needs a file outside your lane, stop and ask the coordinator; do
not edit it yourself. New lanes are added to this table and to `.github/lanes.toml` when they
start.

`.github/lanes.toml` is the exact map of lanes to path patterns. The CI check "Lane
ownership" reads the PR's `lane:<name>` labels (`api-db`, `email-reading`, `core`, `exam`,
`test-writer`, `refactor`, `shared`) and fails on any changed file that none of them owns, and
on a PR without a lane label. A step's PR carries its lane plus `test-writer` for its
acceptance tests. Only the coordinator sets lane labels, and `lane:shared` (which owns
`scripts/`, `.github/` and the other shared files) is the coordinator's alone. The check
runs the script and the lane map from the base branch, so a PR cannot widen its own lane;
a PR that changes a CI gate (`.github/lanes.toml`, `scripts/check_lane.py`, a workflow,
`.gitleaks.toml`, `.gitleaks-dir.toml`, `.gitleaksignore`, or the tests of the lane check, the gitleaks config and
repository hygiene) fails unless it carries `lane:shared`, whatever other lane owns the file.

## What is allowed

- Change the files of your lane within the approved spec.
- Add tests, fixtures and test helpers for your lane.
- Change the schema (API and database lane only) as a model change plus an Alembic migration
  in the same PR.
- Add a dependency when the spec needs it, in `pyproject.toml` through the coordinator.
- Mock external services (Gmail, Drive, HubSpot, Sheets, Claude) in tests.

## What is forbidden

- Committing to `main`; merging before the coordinator review, green CI and handled
  CodeRabbit comments.
- Writing code before D approves the spec, or building more than the spec says.
- An implementer reading or changing the acceptance tests, or a test writer reading the
  implementation, before the step is merged.
- Changing files outside your lane.
- Skipping, deleting or weakening a test to get green; `# noqa`, `type: ignore` or
  `# nosemgrep: <rule>` without a comment saying why; raising a CI threshold (complexity,
  duplication, coverage) to let a change through.
- Computing money with an LLM. Claude extracts values and quotes their source; sums,
  revenue, balances, reconciliation and rule verdicts are Python with `Decimal`.
- Sending anything out without a recorded human approval. The recipient comes from code (the
  case's thread or the recorded sender), never from model output. The agent has no send tool.
- Letting email or PDF content act as instructions. It goes into prompts inside explicit tags
  as data and never picks recipients, tools or steps.
- Writing to the database from anywhere but the API, including from the agent.
- Calling the API with another role's key: the filter uses the filter key, the agent the
  agent key; the human key belongs only to a person. Putting a key in the repository, a log
  line, an exception message or an API answer.
- Putting MCA-specific logic in the core; it belongs in `packs/mca/`.
- Merging cases, or linking an email to a case by sender alone.
- Secrets in the repository, logs or PRs. Secrets live only in `.env` (template
  `.env.example`); `credentials.json` and `token.json` are git-ignored. Do not read `.env`,
  `credentials.json` or `token.json`.
- Network access in tests (the only exception is the PostgreSQL connection of `db`-marked
  tests), and mocking PostgreSQL.
- History in repository docs (rule zero).

## Database

- PostgreSQL 16 via SQLAlchemy 2 and psycopg 3; URLs look like
  `postgresql+psycopg://user:pass@host:5432/db`.
- Every schema change is a model change plus an Alembic migration
  (`make migration name=...`). Read the generated file: autogenerate misses renames and
  server-default changes. `tests/test_migrations.py` fails if models and migrations differ.
- Constraint names come from the naming convention in `db/models.py`; statuses are strings
  with CHECK constraints, not PostgreSQL enum types. Each CHECK takes its values from the
  `StrEnum` of `domain.py`.
- `events.type` has a CHECK from `EventType`; every event payload is built by its model in
  `domain.py` (`EVENT_PAYLOADS`), so a new event type or field starts there.
- `outbox` has a CHECK that a row cannot be `approved` or `sent` without `approved_at`.
- `case_threads` links a case to its threads (one thread can belong to several cases);
  `case_flags` holds what a human must review (a hard flag blocks anything going out for its
  case, a soft one blocks follow-up requests); `outbox.message_id_header` finds a case by
  `References`.

## Commands

```bash
make install    # package with dev tools + pre-commit hooks
make keys       # print a new API key for each role, for .env (writes nothing)
make format     # ruff fix + format
make lint       # ruff check + format check
make typecheck  # mypy --strict on src/mca_intake
make rules      # import-linter, duplicated code (pylint), semgrep rules and their tests
make secrets    # gitleaks on the git history and the working tree (needs gitleaks)
make test       # pytest with coverage; total below 90% fails
make diff-cover # after make test: coverage of changed lines vs origin/main, below 90% fails
make check      # lint + typecheck + rules + test
make up         # docker compose: Postgres, migrations, API on :8000
make down       # stop the stack
make db         # Postgres only (tests and host development need it)
make migrate    # alembic upgrade head on DATABASE_URL
make migration name=...  # autogenerate a migration, then review it
```

CI checks every PR; any failed check blocks the merge:

| Check | What fails it |
|---|---|
| Branch & PR title | a branch other than `feature/<name>` or `fix/<name>`; a title that is not Conventional Commits |
| Lane ownership | a changed file outside the PR's `lane:<name>` labels, or no lane label |
| Secrets | gitleaks finds a key, token, private key or database URL with a password anywhere in the git history or the working tree (`.gitleaks.toml`; the working-tree scan also skips git-ignored tool caches, `.gitleaks-dir.toml`); inline `gitleaks:allow` comments do not count |
| Lint & type check | ruff (including the complexity limits) or mypy |
| Architecture rules | `make rules`: an import across a forbidden boundary, duplicated code, a semgrep rule |
| Tests (Python 3.11), Tests (Python 3.12) | a failing test on PostgreSQL 16 with `REQUIRE_DB=1`; total coverage below 90%; coverage of the PR's changed lines below 90% (diff-cover) |
| Docker build | the image does not build |

The semgrep rules in `semgrep-rules/` forbid: email or document content and secrets in log
lines (positional, keyword and `extra=` arguments), exception messages and API error details;
`except Exception` whose last statement is not a re-raise; the core or the API importing a
domain pack; a `Decimal` made from a float. Three rules guard code that does not exist yet and
apply once it does: a `Recipient` built anywhere but the export module
(`src/mca_intake/export/recipients.py`), a recipient address taken from model output, and
`float` in money code (`packs/mca/`, `money*.py`). Each rule has a test
file next to it (`# ruleid:` and `# ok:` lines) that `make rules` runs.

A nightly workflow (`mutation.yml`, also started by hand) runs mutmut on the core, the
adapters and the service rules (`services/` but `inbound.py`) against the tests that need no database and publishes the surviving mutants; it is a
report, not a PR check. Surviving mutants go to the test writer as work.

A second nightly workflow (`properties-nightly.yml`, also started by hand) runs the property
tests in `tests/properties/` on PostgreSQL with the hypothesis profile `nightly` (many more
random examples than the derandomized `ci` profile of PR checks). It is a report, not a PR
check; a failing example is printed with its reproduction blob, kept in the hypothesis example
database between runs and goes to the test writer as work. Locally, with PostgreSQL up
(`make db`), `REQUIRE_DB=1 HYPOTHESIS_PROFILE=nightly pytest tests/properties` runs the same;
`REQUIRE_DB=1` makes a missing database an error instead of skipped tests.

Locally, the pre-commit hooks run ruff and gitleaks on every commit. CodeRabbit reviews every
PR.

## Code conventions

- Python 3.11+, `src/` layout, type hints everywhere (mypy strict), ruff line length 100.
- Tests go in `tests/`, one file per module. External services are mocked; tests never hit
  the network. PostgreSQL is not mocked: tests marked `db` run on `TEST_DATABASE_URL`
  (a `_test` database, wiped each run), each in a transaction that is rolled back; they are
  skipped locally without a server and required in CI.
- After every edit of a `.py` file a hook in `.claude/settings.json` runs ruff and mypy on
  that file. Fix what it reports before moving on.
- ruff enforces naming, bugbear, pathlib, no `print`, no commented-out code, pylint checks,
  and Google-style docstrings on public names (see `pyproject.toml`). Its size limits sit at
  the current maximum of the code: cyclomatic complexity 9, 9 branches, 6 returns, 39
  statements and 6 arguments per function. pylint fails on 6 or more duplicated lines in
  `src/`. Split a function that hits a limit; never raise the limit.
- import-linter (`[tool.importlinter]` in `pyproject.toml`) keeps the boundaries: the core
  does not import `api`, `db` or `services`; adapters do not import `api`, `db`, `core` or
  `services`; `api` and `db` do not import `core` or `adapters`; `db` does not import `api` or
  `services`; `services` does not import `api`, `core`, `adapters` or `fastapi`; the routers
  (`api/inbound.py`, `api/cases.py`, `api/decisions.py`, `api/blobs.py`) do not import `db` or
  `sqlalchemy`; `domain` imports none of `api`, `db`, `core`, `adapters` and `services`.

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
   export outbox retries only `TransientError`. Never `except Exception: pass`; catch the
   narrowest type, and re-raise with `raise ... from err`.
6. **Logging.** stdlib `logging.getLogger(__name__)`; `structlog` with an event name and
   key-value fields (`case_id`, `source`) once the filter and the agent exist. Never log
   secrets, tokens, connection URLs or document content.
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
    derives an idempotency key (`case_id`, `outbox.id`, file hash). Retry only transient
    errors (429, 5xx, timeouts).
12. **Public API is small and documented.** Names without a leading underscore are the
    module's API and get a Google-style docstring that says what, not how.

## Other docs

- `docs/architecture.md`: how the system is built, component by component.
- `docs/sample-intake-emails.md`: 15 synthetic intake emails with expected outcomes.
- `.claude/skills/README.md`: project skills.
