# mca-intake-pipeline

MCA application intake: Gmail and other sources to Drive, Claude extraction, HubSpot and Sheets.

## Requirements

- Python 3.11+

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
make install          # installs the package with dev tools and the pre-commit hooks
cp .env.example .env  # then fill in the keys; .env is git-ignored
```

## Project layout

```
src/mca_intake/   application package
tests/            pytest tests
.github/          CI workflow and PR template
```

## Contributing

Branches, pull requests, checks and secrets are described in
[CONTRIBUTING.md](CONTRIBUTING.md).
