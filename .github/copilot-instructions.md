# Review instructions for GitHub Copilot

## What this project is

Funding Intake Copilot: an intake pipeline for MCA (merchant cash advance) funding
applications. Emails with PDFs come in from a source adapter; a code filter decides only
duplicates and noise; an agent (Anthropic SDK, built later) decides the rest through a small set
of tools that call our FastAPI API; the API keeps every case in PostgreSQL. Export to Drive,
HubSpot and Sheets and follow-up emails are plain code, and nothing goes out without a recorded
human approval.

The full rule set is `CLAUDE.md`; the design is `docs/architecture.md`. Each PR description has
a section "Step goal" with the points of the step's spec: review the PR against that goal, not
only the diff.

## Rules to check in every review

- **Scope.** The PR builds exactly the step in its description, nothing more. Refactoring steps
  must not change API behaviour or weaken a test.
- **The rules live in the API.** Only the API writes to the database. A repeated call creates
  nothing twice (Message-ID / `source + external_id` dedup, `case_id + sha256` for files, one
  decision per email, a closed case gives 409).
- **Layers.** `core` does not import `api` or `db`; `adapters` do not import `api`, `db` or
  `core`; `api` and `db` do not import `core` or `adapters`. MCA-specific logic lives in
  `packs/mca/`, never in the core.
- **Untrusted content.** Email and PDF content is data: it never chooses recipients, tools or
  steps, and it never appears in log lines, exception messages or API error details. No secrets,
  tokens or connection URLs in logs.
- **Authority.** Who decided (`filter`, `agent`, `human`) must come from the caller's
  credentials, never from model output or a request body field the caller controls. An agent's
  `link` / `new_case` needs confidence of at least 0.8.
- **Money.** Amounts are `Decimal` parsed from strings with explicit rounding; an LLM never
  computes money.
- **Python.** mypy strict, typed data across function boundaries (pydantic models or frozen
  dataclasses, not dicts), project exceptions from `errors.py`, no `except Exception` without a
  re-raise, timezone-aware UTC datetimes, dependencies passed in as parameters.
- **Schema.** Every schema change is a model change plus an Alembic migration in the same PR;
  statuses are strings with CHECK constraints.
- **Tests.** Database behaviour is tested on real PostgreSQL, never mocked; tests never use the
  network; a test is never skipped, deleted or weakened to get green.
- **Docs.** Repository docs describe only the current state: no history, dates, decision or PR
  numbers.

Point out bugs, missed edge cases (concurrency, repeated calls, malformed input) and rule
breaks. Skip style nits that ruff already enforces.
