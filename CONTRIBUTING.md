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
   `feat: add Gmail polling`, `fix(sheets): handle empty rows`.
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
before they are merged. The implementer writes the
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
- at least 90% coverage of new code;
- every CodeRabbit comment fixed or answered;
- only files of your lane changed;
- docs still describe the current state.

### Lanes

| Lane | Owns |
|---|---|
| API and database | `src/mca_intake/api/`, `src/mca_intake/db/`, `migrations/`, their tests; the only lane that changes the schema |
| Email reading | `src/mca_intake/adapters/` and its tests; no database |
| Exam | `tests/fixtures/`, `tests/exam/`, the exam script; no application code |
| Test writer | the acceptance tests of its step in `tests/`; no application code |

Shared files (docs, `pyproject.toml`, `Makefile`, `.github/`, `.claude/`, Docker files,
`.env.example`) change only through the coordinator.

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
- Skipping, deleting or weakening tests; silencing a linter rule without a comment why.
- Money computed by an LLM: amounts and verdicts are Python with `Decimal`.
- Sending anything out without a recorded human approval; recipients chosen by a model.
- Treating email or PDF content as instructions.
- Writing to the database anywhere but the API.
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

## Development commands

`make install` also installs the pre-commit hooks, so lint and format run on every commit.

| Command          | What it does                                  |
|------------------|-----------------------------------------------|
| `make lint`      | ruff lint and format check                    |
| `make format`    | auto-fix lint issues and format code          |
| `make typecheck` | mypy (strict)                                 |
| `make test`      | pytest with coverage                          |
| `make check`     | lint, typecheck and test on your local Python |
| `make up`        | start PostgreSQL, migrations and the API in Docker |
| `make down`      | stop the Docker stack                         |
| `make db`        | start only PostgreSQL (needed by the tests)   |
| `make migrate`   | apply Alembic migrations                      |
| `make migration name=...` | generate a migration; review it before committing |

CI runs the same checks, plus tests on both Python 3.11 and 3.12 against PostgreSQL 16, a
Docker build and a check of the branch name and PR title, so a green `make check` does not
guarantee green CI. Without PostgreSQL the database tests are skipped locally, while in CI
they must pass.
