# Contributing

How to work on `mca-intake-pipeline`: branches, pull requests, checks and secrets.
For what the project does and how to set it up, see [README.md](README.md).

## Workflow

`main` holds only reviewed, green code. Nobody commits to it directly.

Every build stage from 2 on (see [docs/roadmap.md](docs/roadmap.md)) starts with a short
design proposal that D discusses and approves before any code is written.

1. Branch off `main`:
   - `feature/<short-name>` for new functionality, e.g. `feature/gmail-intake`
   - `fix/<short-name>` for bug fixes, e.g. `fix/duplicate-messages`

   Branch names use lowercase letters, digits, `.`, `_` and `-`.
2. Run `make check` locally, then open a pull request into `main` and fill in the PR template.
   CI checks the branch name, the PR title, lint, types and tests; CodeRabbit reviews the diff.
3. The PR title follows [Conventional Commits](https://www.conventionalcommits.org/):
   `feat: add Gmail polling`, `fix(sheets): handle empty rows`.
4. Before merging, wait for the CodeRabbit review and work through every comment: fix what is
   right, and answer the rest on its thread with the reason. Tell D what was fixed and what
   was not. A PR is merged once the review is done, CI is green and every CodeRabbit comment
   is handled.
5. Merge with **Squash and merge**, so each PR becomes one commit on `main` named after the
   PR title.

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
guarantee green CI. Run `make db` before `make check`: without PostgreSQL the database tests
are skipped locally, while in CI they must pass.

Every database change needs an Alembic migration in the same PR; a test fails if the models
and the migrations differ.

## Secrets

`.env`, `credentials.json` and `token.json` are git-ignored. Only `.env.example` with empty
values is committed. Never put keys, tokens or OAuth files in a commit, a PR description or
a log.
