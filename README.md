# mca-intake-pipeline

MCA application intake: Gmail and other sources to Drive, Claude extraction, HubSpot and Sheets.

## Requirements

- Python 3.11+

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
make install          # installs the package with dev tools and the pre-commit hooks
cp .env.example .env  # then fill in the keys
```

## Development commands

| Command          | What it does                          |
|------------------|---------------------------------------|
| `make lint`      | ruff lint and format check            |
| `make format`    | auto-fix lint issues and format code  |
| `make typecheck` | mypy (strict)                         |
| `make test`      | pytest with coverage                  |
| `make check`     | everything CI runs                    |

## Project layout

```
src/mca_intake/   application package
tests/            pytest tests
.github/          CI workflow and PR template
```

## Workflow

`main` holds only reviewed, green code. Nobody commits to it directly.

1. Branch off `main`:
   - `feature/<short-name>` for new functionality, e.g. `feature/gmail-intake`
   - `fix/<short-name>` for bug fixes, e.g. `fix/duplicate-messages`
2. Open a pull request into `main`. CI checks the branch name, the PR title, lint, types and tests; CodeRabbit reviews the diff.
3. The PR title follows [Conventional Commits](https://www.conventionalcommits.org/): `feat: add Gmail polling`, `fix(sheets): handle empty rows`.
4. Merge with **Squash and merge**, so each PR becomes one commit on `main` named after the PR title.

## Secrets

`.env`, `credentials.json` and `token.json` are git-ignored. Only `.env.example` with empty values is committed.
