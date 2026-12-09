# AGENTS.md

The rules for every agent and person working in this repository. They are binding: when a
rule here and a habit differ, the rule wins. Procedures live in the skills ("Docs and skills").

## Project

Funding Intake Copilot turns MCA (merchant cash advance) application emails into cases in
PostgreSQL: a code filter and an agent decide each email through our API, code exports finished
cases, every outgoing email waits for a human. Built and target design: [docs/architecture.md](docs/architecture.md).

## Commands

```bash
make install     # package with dev tools + pre-commit hooks (ruff, gitleaks on each commit)
make keys        # print a new API key per role for .env; writes nothing
make format / lint / typecheck   # ruff fix + format / ruff check + format check / mypy strict
make rules / secrets   # import-linter, pylint duplicates, semgrep + tests (pipx) / gitleaks
make test / diff-cover / check   # pytest, coverage < 90% fails / changed lines / lint..test
make up / down / logs / db   # Docker: PostgreSQL, migrations, API on :8000 / db: PostgreSQL only
make migrate     # alembic upgrade head;  make migration name=...: autogenerate, then review
```

Green means `make db && make check` passes; CI checks more ("CI"). Without PostgreSQL the `db`
tests are skipped locally; `REQUIRE_DB=1` (set in CI) makes a missing database an error.

## Rule zero: docs describe only the current state

Every document in the repository (`AGENTS.md`, `CLAUDE.md`, `README.md`, `docs/`, folder READMEs,
`.claude/`, `.github/`) says only what the project is and how it is built now, what to do, what
is allowed and what is forbidden. No history: no dates, decision, PR or plan stage numbers, words
contrasting the text with an earlier state, or why something changed (`tests/test_docs.py`
checks the markers). Rewrite changed text as if it had always been so. The plan and the decision
and work logs are kept by the owner outside the repository.

## How a step is done

**One step is one spec issue and one PR** (`Closes #N`; `Part of #N` only for a lane-map entry
first); a PR changing several lanes says why. The owner (D) sets goals, approves specs, merges; the
coordinator assigns, checks, opens PRs, brings D only finished work; a test writer tests a step
that changes behaviour; a lane implements it. Agents commit, push and open PRs as the bot.

1. **Spec.** Before any change (a small fix too), a GitHub issue in the spec format of the
   `starting-a-step` skill. D's comment `yes`/`да` makes it a contract: build exactly that; new
   scope needs a new approval, review fixes within the spec none; PRs link it as CI `Spec` says.
   **Docs:** a `fix/docs-[name]` branch changing only `.md` files, none of `AGENTS.md`,
   `CLAUDE.md`, `.claude/`, `.github/`, `.coderabbit/`, needs no spec and no break check.
2. **Branch** off `main`: `feature/[name]` or `fix/[name]` (lowercase, digits, `.`, `_`, `-`).
3. **Tests and code in parallel; the spec is the only contract.** The test writer writes 1–3
   tests per rule in the module's test file on `tests/[step]` from the spec, reading `main`'s
   code only for its interfaces, never the step's implementation; they pass `make lint`. The
   implementer builds the spec in its lane on `feature/[step]` and never sees the tests. Only
   the coordinator links them, as "test N (rule N) fails: expected X, got Y": a bug goes to the
   implementer, a wrong reading to the test writer, an unclear spec to D. `tests/[step]` is
   never its own PR: the coordinator merges it into `feature/[step]`.
4. **Check.** `make db && make check` green while the branch holds only your tests; after
   `tests/[step]` is merged in, only `make lint typecheck` and your own tests; never the suite.
5. **Break check.** The coordinator breaks each rule in the code in turn; each must fail a test.
   A pure refactoring has no test writer; a break no test catches goes to one for a test.
6. **PR** into `main`, opened by the coordinator: Conventional Commits title, every section of
   `.github/pull_request_template.md`, the issue link, the break table, the test writer's "what is
   tested" report (at most 30 lines: per rule, which tests check what; what is deliberately not).
7. **Review.** The coordinator and CodeRabbit's `Spec rules` check compare the PR with the spec;
   an independent reviewer reads the diff, CI and coverage are checked; anything off goes back to
   the lane. Each CodeRabbit comment is fixed or answered on its thread; D hears what was not fixed.
8. **Merge** by D, by squash, no new "yes": CI and CodeRabbit pass, then a `Spec` rerun passes.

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

`.github/lanes.toml` is the exact map; a new lane is added there and here when it starts. Need a
file outside your lane: ask the coordinator. Only the coordinator sets `lane:[name]` labels, one
per lane the PR changes (a step: its lane plus `test-writer`). The lane and spec checks run from
the base branch; a PR changing a CI gate (`lanes.toml`, `scripts/check_lane.py`, `check_spec.py`,
a workflow, the gitleaks configs, `.gitleaksignore`, their tests, the repo hygiene test) needs `lane:shared`.

## Allowed

- Change your lane's files within the approved spec; add tests, fixtures and test helpers.
- Change the schema (API and database lane): a model change plus a migration in one PR.
- Add a dependency the spec needs (`pyproject.toml`, through the coordinator).
- Mock external services (Gmail, Drive, HubSpot, Sheets, Claude) in tests.

## Forbidden

- Committing to `main`; a PR without a spec issue D approved (docs aside, step 1); code beyond
  the spec; merging before review, green CI and handled CodeRabbit comments.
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
- Calling the API with another role's key (filter key for the filter, agent key for the agent,
  the human key only for a person); a key in the repository, a log line, an error or an answer.
- MCA-specific logic in the core; it belongs in `packs/mca/`.
- Merging cases, or linking an email to a case by sender alone. History in docs (rule zero).
- An AI tool named as an author of a file, commit or PR, even co-author; agents commit as the bot.
- Secrets in the repository, logs or PRs; they live only in `.env` (template `.env.example`,
  empty values). `.env`, `credentials.json`, `token.json` are git-ignored; agents never read them.
- Network access in tests (except PostgreSQL for `db`-marked tests); mocking PostgreSQL.

## Database

- PostgreSQL 16, SQLAlchemy 2, psycopg 3; URLs `postgresql+psycopg://user:pass@host:5432/db`.
- Every schema change is a model change plus an Alembic migration; read the generated file
  (autogenerate misses renames and server-default changes). `tests/test_migrations.py` fails
  if models and migrations differ.
- Constraint names follow the naming convention of `db/models.py`; statuses are strings with
  CHECK constraints from the `StrEnum`s of `domain.py`, never PostgreSQL enum types.
- `events.type` has a CHECK from `EventType`; every payload is built by its model in
  `EVENT_PAYLOADS`, so a new event type or field starts in `domain.py`. A CHECK keeps `outbox`
  rows from being `approved` or `sent` without `approved_at`.
- `db` tests run on `TEST_DATABASE_URL` (a `_test` database wiped each run), each rolled back.

## Python conventions

Python 3.11+, `src/` layout, mypy strict, ruff line length 100. ruff (`pyproject.toml`) enforces
naming, bugbear, pathlib, no `print`, no commented-out code, Google-style docstrings and
per-function limits: complexity 9, 9 branches, 6 returns, 39 statements, 6 arguments; pylint fails
on 6 duplicated lines in `src/`. Split a function that hits a limit. import-linter keeps the
boundaries in [docs/architecture.md](docs/architecture.md), "Layout". The linters cannot check:

1. **Typed data:** data that crosses a function boundary is a pydantic model (outside input) or a
   frozen `dataclass`; `dict` only for free-form JSON.
2. **Money is `Decimal`:** parsed from strings, never from `float`; quantized with an explicit
   rounding mode; with its currency where it can vary.
3. **Dependencies as parameters** (session, settings, clients, clock `now`); no module-level mutable
   state; the only singletons are `get_settings()` and `get_engine()`.
4. **Small, pure functions:** decisions over typed data, I/O at the edges in adapters; split one
   that does both.
5. **Own exceptions** from `errors.py` (`IntakeError`, `TransientError`, `PermanentError`, ...); only
   `TransientError` is retried; catch the narrowest type, `raise ... from err`, never `except Exception: pass`.
6. **Logging:** `logging.getLogger(__name__)`, `structlog` event name + fields (`case_id`, `source`)
   where set up; never secrets, tokens, URLs or document content.
7. **Type hints everywhere,** tests too; no `Any` unless free-form; `Literal`/`StrEnum`/`NewType` for ids.
8. **One test per behaviour,** failing without the change, named after it
   (`test_reply_links_to_case_by_thread_key`); one test file per module; fixtures over setup copies.
9. **No speculative abstractions** (base classes, factories, plugins) before a second real
   implementation (`Source`, packs are planned); three similar lines are fine.
10. **Explicit over clever:** early returns, no mutable defaults, `pathlib`, `datetime.now(UTC)`.
11. **Idempotent by design:** every outside write has a key (`case_id`, `outbox.id`, file hash); retry only 429, 5xx, timeouts.
12. **Small documented public API:** public names get a Google-style docstring (what, not how).

## CI

Every PR runs these checks and a CodeRabbit review; any failed check blocks the merge:

| Check | What fails it |
|---|---|
| Branch & PR title | a branch other than `feature/[name]` or `fix/[name]`; a title that is not Conventional Commits |
| Lane ownership | a changed file outside the PR's `lane:[name]` labels, or no lane label |
| Spec | the PR body names no issue as `Closes #N` or `Part of #N` (any case, the first counts; `Part of` for a preparation keeps the issue open); the issue is missing or closed; no `yes`/`да` comment by the owner (never the bot) after the issue's last edit; a docs-only `fix/docs-` PR passes without an issue. The owner's comment on an issue reruns `Spec` on every open PR naming it (`spec-rerun.yml`), no manual step |
| Secrets | gitleaks finds a key, token, private key or database URL with a password in the history or the working tree (`.gitleaks.toml`; the tree scan skips git-ignored tool caches, `.gitleaks-dir.toml`); inline `gitleaks:allow` does not count, a false positive is fixed in `.gitleaks.toml` |
| Lint & type check | ruff (with the size limits) or mypy |
| Architecture rules | `make rules`: a forbidden import, duplicated code, a semgrep rule |
| Tests (Python 3.11), Tests (Python 3.12) | a failing test on PostgreSQL 16 with `REQUIRE_DB=1`; coverage below 90% in total or on changed lines |
| Docker build | the image does not build |

Semgrep rules and nightly reports (mutation, property tests): [docs/architecture.md](docs/architecture.md),
"Checks"; nightly findings go to the test writer.

## Docs and skills

[docs/architecture.md](docs/architecture.md): components, data flow, API and role rights, tables,
filter, layout, import boundaries, checks. [tests/fixtures/README.md](tests/fixtures/README.md): exam
fixtures. [packs/README.md](packs/README.md): packs. [CLAUDE.md](CLAUDE.md): Claude Code specifics.
[README.md](README.md): quick start. Skills, one folder each in `.claude/skills/`:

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
