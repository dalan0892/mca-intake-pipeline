# Decisions

Decisions made so far, newest last. Each one says what was decided and why. When a decision
changes, add a new entry that supersedes the old one instead of editing history.

## D1. A deterministic workflow, not an agent

Fixed steps run by our own engine; Claude is called as a function that returns JSON. It has
no tools and decides nothing about the flow. Reason: reproducibility and an audit trail matter
more than flexibility in a lending pipeline; this is the "workflow" shape that Anthropic's
"Building effective agents" recommends starting with. An agent (RAG over the knowledge base)
is at most an optional stage 11.

## D2. PostgreSQL 16, not SQLite

Supersedes the SQLite plan shown in `pipeline.png` and in `architecture.md` section 6.
State lives in PostgreSQL 16 (SQLAlchemy 2, psycopg 3, Alembic). Reason: the step queue
needs safe concurrent claiming (`SELECT ... FOR UPDATE SKIP LOCKED`), several workers must
not hit `database is locked`, and "Postgres-backed durable steps" (the DBOS pattern) is also
what we would run in production. Docker Compose runs it locally (`make up`, `make db`).

## D3. Generic core plus domain packs

The core knows nothing about MCA. Everything domain-specific is configuration in a pack:
`packs/mca/` (`doc_types.yaml`, `schemas/*.json`, `rules.yaml`, `checks.py`, `templates/`,
`crm_map.yaml`, `SKILL.md`, later `knowledge/`). `packs/construction/` is a second pack with
the same files, which proves the split. If a change only works for MCA, it belongs in the pack.

## D4. Source-agnostic ingest

The core depends on one interface, `Source.fetch_new()`, which yields normalized
`InboundItem`s (`source`, `external_id`, `thread_key`, `sender`, `body`, `attachments`,
`received_at`). Gmail is the first adapter; a web form, Drive upload, webhook or local
folder come later. Dedup by `(source, external_id)` plus attachment content hash, so the same
PDF arriving by two paths does not create a second case.

## D5. Dedicated intake mailbox, the service classifies everything

Supersedes the `intake` label shown in `pipeline.png` and suggested in `architecture.md`
section 7. The Gmail account is dedicated to intake. There is no Gmail filter and no
`intake` label: the service reads all inbound mail and classifies each item itself (reply in
a case thread, new application, question, irrelevant, unsure). It marks the result with the
labels `processed`, `ignored` and `needs-review`. Reason: a filter silently drops what it
does not match; classification by the service is visible, testable and source-agnostic.
Follow-up: `GMAIL_INTAKE_LABEL` in `.env.example` is left over from the old plan; remove it in
stage 3.

## D6. Claude classifies and extracts; code computes money and verdicts

Claude assigns document types and fills JSON schemas with `page` and `source_text` per field.
Sums, revenue, balances, reconciliation and every rule decision are Python with `Decimal`.
Never ask a model for a total or a verdict.

## D7. Outgoing email only after human `/approve`

Code may create drafts. Nothing calls the send path without a recorded approval
(`outbox` has a CHECK that `approved`/`sent` rows have `approved_at`). The recipient comes from
code (the case's thread or the recorded sender), never from model output.

## D8. Extraction is checked by code (from the architecture review)

- **Balance reconciliation is a quality gate**, not only a business check: opening balance +
  transactions = closing balance, per statement and per month, plus continuity between
  months and no missing months. On mismatch: one automatic retry that tells Claude the exact
  difference, then `needs_review`.
- **Quotes are verified per page**: the normalized `source_text` must occur in the pdfplumber
  text of the cited page, and the value must follow from the quote. Otherwise the field is
  `unverified` and goes to review.
- **Scan fallback**: a page without a text layer (fewer than N characters from pdfplumber) is
  sent to Claude as a PDF document (vision) instead of empty text.
- **Confidence comes from checks**, not from the model's self-report; `needs_review` carries
  reasons (reconciliation failed, unverified field, unclear classification, several
  accounts or owners).
- **Eval set with field accuracy**: synthetic packages with expected JSON, `make eval`,
  accuracy per field and per document type, cost per case.

## D9. Untrusted content stays data

Email bodies and PDFs go into prompts inside explicit tags as data; they never choose
recipients, tools or steps. The extraction schema gets a `suspicious_instructions` flag that
the approval card shows.

## D10. Engineering workflow

- Branches `feature/<name>` and `fix/<name>` off `main`; never commit to `main`.
- PR titles in Conventional Commits; **squash merge**, so the PR title is the commit.
- `make check` before every PR; CI runs lint, mypy, tests on 3.11 and 3.12, branch/title check.
- **CodeRabbit** reviews every PR.
- D discusses each stage from 2 on in detail before it is built (see `roadmap.md`).
