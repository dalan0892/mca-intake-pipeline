# Contributing

How to work on `mca-intake-pipeline`: branches, pull requests, checks and secrets.
For what the project does and how to set it up, see [README.md](README.md).

## Workflow

`main` holds only reviewed, green code. Nobody commits to it directly.

1. Branch off `main`:
   - `feature/<short-name>` for new functionality, e.g. `feature/gmail-intake`
   - `fix/<short-name>` for bug fixes, e.g. `fix/duplicate-messages`

   Branch names use lowercase letters, digits, `.`, `_` and `-`.
2. Run `make check` locally, then open a pull request into `main` and fill in the PR template.
   CI checks the branch name, the PR title, lint, types and tests; CodeRabbit reviews the diff.
3. The PR title follows [Conventional Commits](https://www.conventionalcommits.org/):
   `feat: add Gmail polling`, `fix(sheets): handle empty rows`.
4. Merge with **Squash and merge**, so each PR becomes one commit on `main` named after the
   PR title.

## Development commands

`make install` also installs the pre-commit hooks, so lint and format run on every commit.

| Command          | What it does                                  |
|------------------|-----------------------------------------------|
| `make lint`      | ruff lint and format check                    |
| `make format`    | auto-fix lint issues and format code          |
| `make typecheck` | mypy (strict)                                 |
| `make test`      | pytest with coverage                          |
| `make check`     | lint, typecheck and test on your local Python |

CI runs the same checks, plus tests on both Python 3.11 and 3.12 and a check of the branch
name and PR title, so a green `make check` does not guarantee green CI.

## Secrets

`.env`, `credentials.json` and `token.json` are git-ignored. Only `.env.example` with empty
values is committed. Never put keys, tokens or OAuth files in a commit, a PR description or
a log.
