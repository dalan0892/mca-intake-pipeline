# Decisions

Decisions made so far, newest last. Each one says what was decided and why. When a decision
changes, add a new entry that supersedes the old one instead of editing history.

## D1. A deterministic workflow, not an agent (superseded by D11)

Fixed steps run by our own engine; Claude is called as a function that returns JSON. It has
no tools and decides nothing about the flow. Reason: reproducibility and an audit trail matter
more than flexibility in a lending pipeline; this is the "workflow" shape that Anthropic's
"Building effective agents" recommends starting with. An agent (RAG over the knowledge base)
is at most an optional stage 11.

## D2. PostgreSQL 16, not SQLite (step queue superseded by D11)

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

## D11. An agent with tools over our API instead of our own step engine

Supersedes D1 and the step-queue part of D2 (6 December 2026). The step engine (`steps`
table, workers, `FOR UPDATE SKIP LOCKED`, leases, a watchdog, step retries) is dropped; it
was never built, and the `steps` table is removed. Emails the code filter cannot settle go to
an agent: one email per run, `max_turns`, a fixed model, only our tools (`list_new_emails`,
`get_email`, `find_case`, `record_decision`, `flag_for_review`). The tools are thin wrappers
over FastAPI, called directly from code (Anthropic SDK tool runner). What stays from D1:
the rules and every write to the database are checked by code in the API, not by the model.
The agent has nothing that sends anything out. PostgreSQL 16 (D2) stays.

## D12. The rules live in the API

Dedup by Message-ID, the References lookup, file dedup by `case_id + sha256` and the open-case
check are API rules. A repeated call never creates anything twice. Linking to a closed case
gets 409; the agent then flags it for a human.

## D13. Code filter before the agent; a thread is only a candidate

The filter decides on its own only duplicates (Message-ID; one email can reach two
mailboxes) and noise (auto-replies by headers). A broker can send a new company into an old
thread, so a thread or References match only gives a candidate case: the agent confirms the
company, or raises a hard flag and the email stays out of the case. One thread can therefore
belong to several cases (`case_threads`), and the Message-ID of our sent emails is stored
(`outbox.message_id_header`), because an auto-reply with another subject can land in another
Gmail thread.

## D14. Flags and confidence

Below ~0.8 confidence a decision goes to a human (`case_flags`). A hard flag blocks anything
going out for its case; a soft one ("possible duplicate") blocks only follow-up requests.
Cases are never merged.

## D15. Export is plain code

A small outbox with retries of transient errors (1 / 5 / 30 min) sends finished cases to Drive,
HubSpot and Sheets, builds the summary and sends emails a human approved (D7 stands). No LLM.

## D16. Intake cases as evals; MCP for other clients later

The 26 intake cases become evals in CI, starting with cases 1, 2 and 8; every decision of the
filter and the agent is written to `events`, and the agent starts in shadow mode. An MCP
server over the same API comes after the Gmail adapter, for other clients (Claude Desktop,
Copilot, a summary agent); the intake agent does not use it.

## D17. API tests on a real PostgreSQL

No mocks for the database: schema tests (uniqueness, CHECK, cascades, migration round trip),
one or more tests per API rule, and at the end of stage 2 the case 1 → 8 → 2 emails run
through the API and are compared with their expected results. Each test runs in a
transaction that is rolled back.
