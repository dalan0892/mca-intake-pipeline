# Roadmap

The build is split into 11 stages. The numbers match the yellow circles in
[pipeline.png](pipeline.png) (the diagram predates [decisions](decisions.md) D2 and D5: it
still shows SQLite and an `intake` label).

> **Before building stage 2 or any later stage:** D wants to discuss the stage in detail
> first. Start a stage with a short design proposal (tables, interfaces, open questions) and
> wait for agreement before writing code.

| # | Stage | Status |
|---|---|---|
| 1 | Skeleton | done (PR 6) |
| 2 | Step engine | next, to discuss |
| 3 | Gmail + Drive ingest | planned |
| 4 | Parse, classify, extract, eval | planned |
| 5 | Rules, `check_package`, pack skill | planned |
| 6 | Follow-up draft and `/approve` | planned |
| 7 | HubSpot + Google Sheets | planned |
| 8 | API + MCP server | planned |
| 9 | Morning digest, optional n8n flow | planned |
| 10 | Tests, synthetic packages, README, demo video | planned |
| 11 | RAG agent over `knowledge/` | optional |

## 1. Skeleton (done)

Repository, CI, Claude Code setup, `src/` layout, settings, PostgreSQL 16 schema with Alembic
(`cases`, `inbound_items`, `documents`, `steps`, `events`, `outbox`), FastAPI `/health`,
docker-compose (`db`, `migrate`, `api`), `Source` protocol and `InboundItem`.

## 2. Step engine

- Queue on the `steps` table, claimed with `SELECT ... FOR UPDATE SKIP LOCKED`.
- Retries for transient errors only (429, 5xx, timeouts) after 1, 5 and 30 minutes; other
  errors go straight to `failed` + `needs_review`.
- Recovery of stuck steps by an expiring lease (`locked_until`), not by "running for too long".
- Every transition writes to `events` (audit trail).
- Email sending gets its own protocol later: `sending` → `sent`, check Gmail before a retry.
- Test fixtures: inbound test emails as fixtures start here (see "Test harness").

## 3. Gmail + Drive ingest

- Gmail adapter implementing `Source`: dedicated mailbox, reads all inbound mail, no filter
  (D5). Polling for the demo; `historyId` sync and push as the production option.
- Dedup by `(source, external_id)` and attachment hash; case linking by `thread_key`, then
  sender + company; ambiguity goes to `needs-review`.
- Labels `processed`, `ignored`, `needs-review` set by the service.
- `store_files`: attachments to Drive (Clients folder, `DRIVE_ROOT_FOLDER_ID`), dedup by hash.
- Remove `GMAIL_INTAKE_LABEL` from settings and `.env.example`.
- Fixtures: the 15 synthetic emails in [sample-intake-emails.md](sample-intake-emails.md).

## 4. Parse, classify, extract, eval

- pdfplumber for text and tables; pages without text go to Claude as a PDF document.
- `classify` (a cheaper model is fine) and `extract` (JSON schema per document type, with
  `page` and `source_text` per field, cached by file hash).
- Quote verification per page; bank statement transactions parsed by code from tables where
  possible, Claude labels only the header and unclear counterparties.
- Synthetic statement generator with `expected.json` per package, and `make eval` with
  accuracy per field.

## 5. Rules, `check_package`, skill

- `packs/mca/rules.yaml` and `checks.py`: completeness, revenue, other MCA positions, balance
  reconciliation and month continuity, all with `Decimal`.
- `needs_review` with reasons.
- `packs/mca/SKILL.md` so Claude Desktop / Code can work with cases through the MCP server.

## 6. Follow-up draft and `/approve`

Claude drafts the follow-up from `templates/`; a human approves through `/approve`; `send`
replies in the same Gmail thread (`threadId`, `In-Reply-To`, `References`). The client's
reply is ingested into the same case.

## 7. HubSpot + Google Sheets

Idempotent sync through the outbox: HubSpot upsert by `case_id`, Sheets row by `case_id`,
mapping from `crm_map.yaml`.

## 8. API + MCP

FastAPI `/cases`, `/drafts/send`, `/steps/retry`, `/stats`, `/approve`; an MCP server
(FastMCP) on top of the API.

## 9. Morning digest, optional n8n

Daily summary at 8:00 with new, complete, waiting and `needs_review` cases. Optional n8n
flow (Gmail trigger → API).

## 10. Tests, synthetic packages, README, video

Ten synthetic packages including bad cases (scan without text, missing month, table split
across pages, another MCA's debits, email with a prompt injection), the eval table in the
README, a demo video.

## 11. RAG agent (optional)

An agent over `packs/<pack>/knowledge/`, only if it pays for itself.

## Test harness

- **Stages 2–3:** inbound emails as fixtures (`tests/fixtures/`), starting with the 15 in
  `sample-intake-emails.md`, each with its expected classification and case linking.
- **Stage 4:** a synthetic bank statement generator (PDFs plus `expected.json`) and
  `make eval` that reports field accuracy per document type and cost per case.
- **Stage 10:** the generator grows into the ten demo packages, bad cases included.
