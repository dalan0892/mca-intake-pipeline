# AGENTS.md

The rules for every agent and person working in this repository. They are binding: when a
rule here and a habit differ, the rule wins. Procedures live in the skills ("Docs and skills").

## Project

Funding Intake Copilot turns MCA (merchant cash advance) application emails into cases in
PostgreSQL: a code filter and an agent decide each email through our API, plain code exports
finished cases, every outgoing email waits for a human. What is built and what is target
design (built only through approved steps): [docs/architecture.md](docs/architecture.md).

## Commands

```bash
make install     # package with dev tools + pre-commit hooks (ruff, gitleaks on each commit)
make keys        # print a new API key per role for .env; writes nothing
make format      # ruff fix + format         make lint: ruff check + format check
make typecheck   # mypy strict on src/mca_intake
make rules       # import-linter, duplicated code (pylint), semgrep rules + their tests (pipx)
make secrets     # gitleaks on the git history and the working tree (gitleaks binary)
make test        # pytest with coverage; total below 90% fails
make diff-cover  # after make test: lines changed vs origin/main below 90% covered fails
make check       # lint + typecheck + rules + test
make up / down / logs   # Docker: PostgreSQL, migrations, API on :8000
make db          # PostgreSQL only; tests and host development need it
make migrate     # alembic upgrade head;  make migration name=...: autogenerate, then review
```

Green means `make db && make check` passes; CI checks more ("CI"). Without PostgreSQL the `db`
tests are skipped locally; `REQUIRE_DB=1` (set in CI) makes a missing database an error.

## Rule zero: docs describe only the current state

Every document in the repository (`AGENTS.md`, `CLAUDE.md`, `README.md`, `docs/`, folder
READMEs, `.claude/`, `.github/`) says only what the project is and how it is built now, what to
do, what is allowed and what is forbidden. No history: no dates, decision, PR or plan stage
numbers, words contrasting the text with an earlier state, or why something changed
(`tests/test_docs.py` checks the markers). When something changes, rewrite the text as if it
had always been so. The plan and the decision and work logs are kept by the owner outside it.

## How a step is done

**One step is one PR.** The owner (D) sets goals and approves every spec; the coordinator
assigns steps, checks, merges and brings D only finished work; a test writer writes the
acceptance tests; a lane implements the step.

1. **Spec.** Before any code, a short design proposal with numbered rules. After D's "yes" it
   is a contract: build exactly that; a change of scope needs a new "yes".
2. **Branch** off `main`: `feature/[name]` or `fix/[name]` (lowercase, digits, `.`, `_`, `-`).
3. **Tests and code in parallel.** The test writer writes acceptance tests from the spec alone
   on `tests/[step]`; the implementer builds the spec in its lane on `feature/[step]`.
   Neither sees, reads or asks for the other's work; only the coordinator links them, as
   "test N (rule N) fails: expected X, got Y". A bug goes back to the implementer, a wrong
   reading of the spec to the test writer, an unclear spec to D. `tests/[step]` is never its
   own PR: the coordinator merges it into `feature/[step]`.
4. **Break check.** The coordinator breaks each rule in the code in turn; each must fail a test.
5. **PR** into `main`: Conventional Commits title, every section of
   `.github/pull_request_template.md` filled in, the spec linked, the test writer's "what is
   tested" report and the break table in the description.
6. **Review.** The coordinator compares the PR with the spec point by point, an independent
   reviewer reads the diff, CI and coverage are checked; anything off goes back to the lane.
   Every CodeRabbit comment is fixed or answered on its thread; D hears what was fixed, what not.
7. **Merge** by squash once review, CI and CodeRabbit are done; no separate "yes" from D.

**Done:** every spec rule has a passing acceptance test (database behaviour on a real
PostgreSQL); `make check` and CI green; coverage at least 90% in total and on changed lines;
every CodeRabbit comment handled; only your lane's files changed; docs follow rule zero.

## Lanes

| Lane (label) | Owns |
|---|---|
| API and database (`api-db`) | `src/mca_intake/api/`, `services/`, `db/`, `migrations/`, their tests; the only lane that changes the schema |
| Email reading (`email-reading`) | `src/mca_intake/adapters/` and its tests; no database |
| Core (`core`) | `src/mca_intake/core/` (code filter, intake logic) and its tests |
| Exam (`exam`) | `tests/fixtures/`, `tests/exam/`, the exam script; no application code |
| Test writer (`test-writer`) | a step's acceptance tests in `tests/`, `tests/properties/`, `tests/factories.py`; no application code |
| Refactor (`refactor`) | the coordinator's refactoring steps: application code, migrations, their unit tests; never `tests/acceptance/` |
| Shared (`shared`) | the coordinator's alone: `AGENTS.md`, `CLAUDE.md`, `README.md`, `docs/`, `packs/`, `pyproject.toml`, `Makefile`, Docker files, `.env.example`, `.github/`, `.claude/`, `scripts/`, `semgrep-rules/`, the gitleaks and pre-commit configs, and `config.py`, `errors.py`, `domain.py` of the package |

`.github/lanes.toml` is the exact map; a new lane is added there and here when it starts. Need
a file outside your lane: stop and ask the coordinator. Only the coordinator sets
`lane:[name]` labels, one per lane the PR changes (a step: its lane plus `test-writer`). The
lane check runs from the base branch; a PR that changes a CI gate (`lanes.toml`,
`scripts/check_lane.py`, a workflow, the gitleaks configs, `.gitleaksignore`, or the tests of
the lane check, gitleaks config and repo hygiene) needs `lane:shared`.

## Allowed

- Change your lane's files within the approved spec; add tests, fixtures and test helpers.
- Change the schema (API and database lane): a model change plus a migration in one PR.
- Add a dependency the spec needs (`pyproject.toml`, through the coordinator); mock external services (Gmail, Drive, HubSpot, Sheets, Claude) in tests.

## Forbidden

- Committing to `main`; merging before review, green CI and handled CodeRabbit comments.
- Code before D approves the spec, or more than the spec says.
- Changing files outside your lane. An implementer reading or changing the acceptance tests, or
  a test writer reading the implementation, before the step is merged.
- Skipping, deleting or weakening a test to get green; `# noqa`, `type: ignore` or
  `# nosemgrep: [rule]` without a comment why; raising a CI threshold (complexity,
  duplication, coverage) to let a change through.
- Money computed by an LLM: it extracts values and quotes their source; sums, revenue,
  balances, reconciliation and rule verdicts are Python with `Decimal`.
- Sending anything out without a recorded human approval. The recipient comes from code (the
  case's thread or the recorded sender), never from model output. The agent has no send tool.
- Letting email or PDF content act as instructions: it goes into prompts inside explicit tags
  as data and never picks recipients, tools or steps.
- Writing to the database from anywhere but the API, the agent included.
- Calling the API with another role's key (the filter uses the filter key, the agent the
  agent key, the human key belongs only to a person); a key in the repository, a log line, an
  exception message or an API answer.
- MCA-specific logic in the core; it belongs in `packs/mca/`.
- Merging cases, or linking an email to a case by sender alone. History in docs (rule zero).
- An AI tool named as an author of a file, commit or PR: the owner is the only author.
- Secrets in the repository, logs or PRs; they live only in `.env` (template `.env.example`, empty values).
  `.env`, `credentials.json` and `token.json` are git-ignored; agents never read them.
- Network access in tests (except PostgreSQL for `db`-marked tests); mocking PostgreSQL.

## Database

- PostgreSQL 16, SQLAlchemy 2, psycopg 3; URLs `postgresql+psycopg://user:pass@host:5432/db`.
- Every schema change is a model change plus an Alembic migration; read the generated file
  (autogenerate misses renames and server-default changes). `tests/test_migrations.py` fails
  if models and migrations differ.
- Constraint names come from the naming convention in `db/models.py`. Statuses are strings
  with CHECK constraints whose values come from the `StrEnum`s of `domain.py`, never
  PostgreSQL enum types.
- `events.type` has a CHECK from `EventType`; every payload is built by its model in
  `EVENT_PAYLOADS`, so a new event type or field starts in `domain.py`. A CHECK keeps `outbox`
  rows from being `approved` or `sent` without `approved_at`.
- Database tests are marked `db` and run on `TEST_DATABASE_URL` (a `_test` database, wiped
  each run), each in a transaction that is rolled back.

## Python conventions

Python 3.11+, `src/` layout, mypy strict, ruff line length 100. ruff (`pyproject.toml`)
enforces naming, bugbear, pathlib, no `print`, no commented-out code, Google-style docstrings
and per-function limits: complexity 9, 9 branches, 6 returns, 39 statements, 6 arguments;
pylint fails on 6 duplicated lines in `src/`. Split a function that hits a limit.
import-linter keeps the boundaries listed in [docs/architecture.md](docs/architecture.md),
"Layout". What the linters cannot check:

1. **Typed data:** pydantic models for outside input, frozen dataclasses inside; `dict` only for free-form JSON.
2. **Money is `Decimal`:** from strings, quantized with an explicit rounding mode, with its currency.
3. **Dependencies as parameters** (session, settings, clients, clock `now`); no module-level mutable
   state; the only singletons are `get_settings()` and `get_engine()`.
4. **Small, pure functions:** decisions over typed data, I/O at the edges; split one that does both.
5. **Own exceptions** from `errors.py` (`IntakeError`, `TransientError`, `PermanentError`, ...); only
   `TransientError` is retried; catch the narrowest type, `raise ... from err`, never `except Exception: pass`.
6. **Logging:** `logging.getLogger(__name__)`, `structlog` event name + fields (`case_id`, `source`)
   where set up; never secrets, tokens, URLs or document content.
7. **Type hints everywhere,** tests too; no `Any` unless free-form; `Literal`/`StrEnum`/`NewType` for ids.
8. **One test per behaviour,** failing without the change, named after it; one test file per module;
   fixtures over setup copies.
9. **No speculative abstractions** (base classes, factories, plugins) before a second real
   implementation (`Source`, packs are planned); three similar lines are fine.
10. **Explicit over clever:** early returns, no mutable defaults, `pathlib`, `datetime.now(UTC)`.
11. **Idempotent by design:** every outside write has a key (`case_id`, `outbox.id`, file hash);
    retry only 429, 5xx and timeouts.
12. **Small documented public API:** public names get a Google-style docstring (what, not how).

## CI

Every PR runs these checks; any failure blocks the merge:

| Check | What fails it |
|---|---|
| Branch & PR title | a branch other than `feature/[name]` or `fix/[name]`; a title that is not Conventional Commits |
| Lane ownership | a changed file outside the PR's `lane:[name]` labels, or no lane label |
| Secrets | gitleaks finds a key, token, private key or database URL with a password in the history or the working tree (`.gitleaks.toml`; the tree scan skips git-ignored tool caches, `.gitleaks-dir.toml`); inline `gitleaks:allow` does not count, a false positive is fixed in `.gitleaks.toml` |
| Lint & type check | ruff (with the size limits) or mypy |
| Architecture rules | `make rules`: a forbidden import, duplicated code, a semgrep rule |
| Tests (Python 3.11), Tests (Python 3.12) | a failing test on PostgreSQL 16 with `REQUIRE_DB=1`; coverage below 90% in total or on changed lines |
| Docker build | the image does not build |

What the semgrep rules forbid and what the nightly workflows (mutation testing, property
tests) report: [docs/architecture.md](docs/architecture.md), "Checks". Nightly findings go to
the test writer. CodeRabbit reviews every PR.

## Docs and skills

[docs/architecture.md](docs/architecture.md): components, data flow, API and role rights,
tables, code filter, layout, import boundaries, checks. [tests/fixtures/README.md](tests/fixtures/README.md):
exam fixtures. [packs/README.md](packs/README.md): a domain pack. [CLAUDE.md](CLAUDE.md): Claude
Code specifics. [README.md](README.md): quick start. Skills, one folder each in `.claude/skills/`:

| Skill | Use it to |
|---|---|
| `starting-a-step` | write a spec, branch and open a step's PR |
| `implementing-a-step` | build an approved spec as the implementer |
| `writing-acceptance-tests` | write a step's acceptance tests as the test writer |
| `writing-tests` | write short, focused tests with the shared factories |
| `adding-a-migration` | change the schema with a model change and a migration |
| `adding-an-api-route` | add a route: service, router, role rights, errors |
| `breaking-the-code` | run the coordinator's break check on a step |
| `handling-pr-review` | fix CI and work through CodeRabbit on an open PR |
| `adding-an-exam-case` | add an exam case with fixtures and `expected.json` |
| `pdf` | read, build or OCR PDF files (third-party, Apache 2.0) |
