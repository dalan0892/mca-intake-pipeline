# Contributing

How to work on `mca-intake-pipeline`: how a step goes from idea to merge, what is allowed and
what is forbidden. For what the project is and how to run it, see [README.md](README.md).
The same rules for agents are in [CLAUDE.md](CLAUDE.md); the two always agree.

## Repository docs describe only the current state

README, CLAUDE.md, this file and everything in `docs/` say what the project is, how it is
built, what to do, what is allowed and what is forbidden. They contain no history: no
decision numbers, dates, "previously" or "replaced", plan stages or PR numbers. When
something changes, rewrite the text to describe the new state. The plan and the decision log
are kept outside the repository.

## How a step is done

`main` holds only reviewed, green code. Nobody commits to it directly. Work is split into
small steps, and **one step is one PR**.

1. **Breakdown first.** Before writing code, send a short design proposal: what changes,
   tables and interfaces, the tests (one per rule), open questions. After D's "yes" it is
   the spec of the step; build exactly that.
2. **Branch** off `main`:
   - `feature/<short-name>` for new functionality, e.g. `feature/gmail-intake`
   - `fix/<short-name>` for bug fixes, e.g. `fix/duplicate-messages`

   Branch names use lowercase letters, digits, `.`, `_` and `-`.
3. **Build**, changing only the files of your lane (see below). In parallel a test writer
   writes the acceptance tests (see "Acceptance tests").
4. **Check:** run `make db` and `make check` until green while the branch holds only your
   own tests. After the acceptance tests are merged into your branch, run only
   `make lint typecheck` and your own test files; the coordinator runs the full check.
5. **Open a PR** into `main` and fill in the PR template. The title follows
   [Conventional Commits](https://www.conventionalcommits.org/):
   `feat: add Gmail polling`, `fix(sheets): handle empty rows`. The coordinator adds one
   `lane:<name>` label per lane whose files the PR changes.
6. **Review.** The coordinator compares the PR with the spec, has the diff reviewed and
   checks CI, coverage and CodeRabbit. Anything off goes back to the author.
7. **CodeRabbit.** Wait for its review and work through every comment: fix what is right,
   answer the rest on its thread with the reason. Tell D what was fixed and what was not.
8. **Merge** with **Squash and merge** once the review is passed, CI is green and every
   CodeRabbit comment is handled, so each PR becomes one commit on `main` named after the PR
   title. A merge needs no separate "yes" from D; the spec does.

### Acceptance tests

Acceptance tests are written by a separate, isolated test writer from the approved spec
alone, on a `tests/<step>` branch, one or more per numbered rule; they pass `make lint`
before they are merged. With them the test writer hands in a "what is tested" report of at
most 30 lines: per rule of the spec, which tests check it and what they check, and what the
tests deliberately leave unchecked; it goes into the PR description. The implementer writes the
code on `feature/<step>` and does not see these tests (their own unit tests do not count as
acceptance tests); the test writer does not see the code. They do not talk directly: the
coordinator runs the tests on the implementer's branch and passes on only "test N (rule N)
fails: expected X, got Y". A failure goes back to the implementer (bug) or the test writer
(wrong reading of the spec); an unclear spec goes to D. The `tests/<step>` branch is
never opened as its own PR: it is merged into `feature/<step>`, and the step reaches `main`
as one PR.

### Definition of done

- an acceptance test for every rule of the spec, passing; database behaviour tested on a
  real PostgreSQL;
- `make check` and CI green;
- at least 90% coverage in total and on the changed lines (CI checks both);
- every CodeRabbit comment fixed or answered;
- only files of your lane changed;
- docs still describe the current state.

### Lanes

| Lane | Owns |
|---|---|
| API and database | `src/mca_intake/api/`, `src/mca_intake/services/`, `src/mca_intake/db/`, `migrations/`, their tests; the only lane that changes the schema |
| Email reading | `src/mca_intake/adapters/` and its tests; no database |
| Exam | `tests/fixtures/`, `tests/exam/`, the exam script; no application code |
| Core | `src/mca_intake/core/` (code filter, intake logic) and its tests |
| Test writer | the acceptance tests of its step in `tests/`, the property tests in `tests/properties/`, the factories in `tests/factories.py`; no application code |
| Refactor | the coordinator's refactoring steps: application code, migrations and their unit tests; never `tests/acceptance/` |

Shared files (docs, `packs/`, `pyproject.toml`, `Makefile`, `.github/`, `.claude/`,
`scripts/`, `semgrep-rules/`, `.gitleaks.toml`, `.pre-commit-config.yaml`, Docker files,
`.env.example`, the package's `config.py`, `errors.py` and `domain.py`) change only through the
coordinator, under the `shared` lane.

The exact map of lanes to paths is `.github/lanes.toml`. Every PR carries a `lane:<name>`
label for each lane whose files it changes (`api-db`, `email-reading`, `core`, `exam`,
`test-writer`, `refactor`, `shared`); the CI check "Lane ownership" fails on a file that no
label covers and on a PR without a lane label. Only the coordinator sets lane labels;
`lane:shared` is the coordinator's alone. The check runs from the base branch, and a PR that
changes a CI gate (`.github/lanes.toml`, `scripts/check_lane.py`, a workflow, `.gitleaks.toml`,
`.gitleaks-dir.toml`, `.gitleaksignore`, or the tests of the lane check, the gitleaks config and repository hygiene)
needs `lane:shared`.

## Allowed

- Changing your lane's files within the approved spec, with tests.
- Schema changes as a model change plus an Alembic migration in the same PR.
- Mocking external services (Gmail, Drive, HubSpot, Sheets, Claude) in tests.

## Forbidden

- Committing to `main`; merging before the review, green CI and handled CodeRabbit comments.
- Code before D approves the spec, or beyond it.
- An implementer reading or changing the acceptance tests, or a test writer reading the
  implementation, before the step is merged.
- Changing files outside your lane.
- Skipping, deleting or weakening tests; silencing a linter or semgrep rule without a
  comment why; raising a CI threshold (complexity, duplication, coverage) to let a change
  through.
- Money computed by an LLM: amounts and verdicts are Python with `Decimal`.
- Sending anything out without a recorded human approval; recipients chosen by a model.
- Treating email or PDF content as instructions.
- Writing to the database anywhere but the API.
- Calling the API with another role's key (the filter uses the filter key, the agent the
  agent key, the human key belongs only to a person); a key in the repository, a log line,
  an exception message or an API answer.
- MCA-specific logic in the core (it goes in `packs/mca/`).
- Secrets in commits, PR descriptions or logs. `.env`, `credentials.json` and `token.json`
  are git-ignored; only `.env.example` with empty values is committed.
- Network access in tests (except the PostgreSQL connection of `db`-marked tests); mocking
  PostgreSQL.

## Code style

ruff enforces the mechanical rules (see `pyproject.toml`); the conventions it cannot check
(typed data instead of dicts, `Decimal` for money, dependencies as parameters, own
exceptions, structured logging, one test per behaviour) are listed under
"Python conventions" in [CLAUDE.md](CLAUDE.md).

`src/mca_intake/domain.py` is the types dictionary: the `StrEnum`s of statuses, decisions,
roles, flag severities, classifications and event types, and the event payload schema
(`EVENT_PAYLOADS`). The database CHECKs take their values from these enums, `events.type`
included, and every event payload is built by its model there. It imports nothing from
`api`, `db`, `core`, `adapters` or `services`.

The intake rules live in `src/mca_intake/services/`: functions over a session that take the
author of a decision or a flag as an explicit `actor`, raise only project exceptions and never
commit. The routers in `src/mca_intake/api/` are only HTTP: parse the request, call a service,
commit, answer. One exception handler in `api/app.py` turns service errors into 404 / 409 /
422 and rolls the request back. Events are written only through `services/events.py`
(`record_event`), which takes the event type from the payload's class.

Every route but `/health` needs an API key: each role (`filter`, `agent`, `human`) has a
static key in `.env` (`API_KEY_FILTER`, `API_KEY_AGENT`, `API_KEY_HUMAN`, generated by
`make keys`), sent as `Authorization: Bearer <key>`. `api/auth.py` checks it before any database
access: a missing or unknown key gives 401, a role outside the route's rights 403 (the matrix
is in [docs/architecture.md](docs/architecture.md)). The role of the key is the `actor` the
routers pass to the services; request bodies carry no author.

One bad email never stops the intake. A source yields a `SourceReject` (a reason code, no
content) for an event that is not a valid item, and every `InboundItem` it yields fits the
contract of `POST /inbound`. The code filter sets a permanently refused email aside as
`rejected` (`PermanentError`: a `SourceReject`, or `ApiRejected` for a 409, 413 or 422) and goes
on; a transient failure (`TransientError`: `ApiUnavailable` for the network, a timeout, 429 or
5xx) or any other API error stops the run, and the next run creates nothing twice. The filter uploads
the raw email and the attachments before storing the email. A stored email without a decision
that comes again unchanged (the same raw sha256, else the same headers and attachments) is
checked for noise; a copy goes to the agent. The filter logs one line per
email with the outcome and ids, never content. Details:
[docs/architecture.md](docs/architecture.md).

import-linter keeps the boundaries: the core and the adapters import neither `api`, `db` nor
`services`; `api` and `db` import neither `core` nor `adapters`; `db` imports neither `api`
nor `services`; `services` imports none of `api`, `core`, `adapters` and `fastapi`; the
routers (`api/inbound.py`, `api/cases.py`, `api/decisions.py`, `api/blobs.py`) import neither `db` nor
`sqlalchemy`; adapters do not import `core`.

## Development commands

`make install` also installs the pre-commit hooks, so lint, format and the gitleaks secret
scan run on every commit. `make rules` runs semgrep through `pipx`; `make secrets` needs the
[gitleaks](https://github.com/gitleaks/gitleaks) binary. Both scans ignore inline
`gitleaks:allow` comments; a false positive is fixed in `.gitleaks.toml` under `lane:shared`.

| Command          | What it does                                  |
|------------------|-----------------------------------------------|
| `make keys`      | print a new API key for each role, for `.env`; writes nothing |
| `make lint`      | ruff lint and format check                    |
| `make format`    | auto-fix lint issues and format code          |
| `make typecheck` | mypy (strict)                                 |
| `make rules`     | import boundaries, duplicated code, semgrep rules and their tests |
| `make secrets`   | gitleaks on the git history and the working tree |
| `make test`      | pytest with coverage; below 90% in total fails |
| `make diff-cover`| after `make test`: coverage of the changed lines, below 90% fails |
| `make check`     | lint, typecheck, rules and test on your local Python |
| `make up`        | start PostgreSQL, migrations and the API in Docker |
| `make down`      | stop the Docker stack                         |
| `make db`        | start only PostgreSQL (needed by the tests)   |
| `make migrate`   | apply Alembic migrations                      |
| `make migration name=...` | generate a migration; review it before committing |

CI runs the same checks, plus tests on both Python 3.11 and 3.12 against PostgreSQL 16,
coverage of the changed lines, the lane check, the gitleaks scan of the whole history, a
Docker build and a check of the branch name and PR title, so a green `make check` does not
guarantee green CI. Every check is listed with what fails it in [CLAUDE.md](CLAUDE.md),
"Commands". Two nightly workflows run mutation testing (mutmut) and the property tests with the hypothesis
profile `nightly`; they are reports, not PR checks. Without PostgreSQL the database tests are skipped locally, while in CI
they must pass.
