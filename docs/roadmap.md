# Roadmap

The plan changed on 6 December 2026 ([decisions](decisions.md) D11–D17): instead of our own
step engine, a code filter plus an agent that works through tools over our API. The old
11-stage plan (step engine first) is replaced by the stages below.

The working plan, with every sub-step and its status, is kept with D outside the repository;
this file is the summary. **One sub-step is one PR.** Before each sub-step D gets a short
design proposal (tables, interfaces, tests, open questions); code starts after D's "yes".
A PR is merged once its review is done, CI is green and every CodeRabbit comment is handled.

| # | Stage | Status |
|---|---|---|
| 0 | Skeleton: repo, CI, PostgreSQL + Alembic, FastAPI `/health`, docker-compose | done (PR 2–8) |
| 1 | Test emails for cases 1, 2, 8 (`.eml`, synthetic PDFs, expected results) | done (outside the repo) |
| 2 | API and schema: the rules live here | in progress |
| 3 | Code filter + `FolderSource` on cases 1, 2, 8 | planned |
| 4 | Tools in code, prompt and agent on 3 emails | planned |
| 5 | Exam script: cases as evals in CI | planned |
| 6 | Schedule: polling and `POST /poll` | planned |
| 7 | Export: outbox to Drive, HubSpot, Sheets, approved emails, summary | planned |
| 8 | Gmail adapter | planned |
| 9 | MCP server for other clients | planned |
| 10 | The remaining intake cases, one at a time | planned |

## 2. API and schema

The rules live in the API: a repeated call never creates anything twice (D12).

- 2.1 Schema: `case_threads`, `case_flags`, `outbox.message_id_header`, `documents.sha256`
  format check; `steps` dropped.
- 2.2 Inbound email: `inbound_items` gets Message-ID, In-Reply-To, References; dedup by
  Message-ID; `GET` new / one email.
- 2.3 `find_case`: by References / `thread_key`, by the Message-ID of our sent emails, by
  company and sender. Returns candidates, not a verdict.
- 2.4 `record_decision` (link / new case / noise): checks that the case is open (a closed one
  gives 409), writes `events`. An email joins a case only when the agent confirms it.
- 2.5 `flag_for_review` and `GET /cases/{id}`.

Tests run on a real PostgreSQL, no mocks (D17).

## 3. Code filter + `FolderSource`

- `FolderSource`: a folder of `.eml` files → `InboundItem` (`external_id` = Message-ID,
  `thread_key` from the References chain). What to use for a file without a Message-ID is
  decided in the 3.1 design.
- The filter decides on its own only duplicates (Message-ID) and noise (auto-replies by
  `Auto-Submitted`, `X-Autoreply`, `Precedence` and similar headers). A thread or References
  match only gives a candidate case to the agent (D13).

## 4. Tools, prompt, agent

- Tools in code: `list_new_emails`, `get_email`, `find_case`, `record_decision`,
  `flag_for_review`, thin wrappers over the API; email text is marked as data.
- Agent on the Anthropic SDK tool runner: one email per run, `max_turns`, a fixed model, only
  our tools, nothing that sends anything out.
- Prompt: with a candidate case, confirm the company is the same, otherwise a hard flag and
  the email stays out of the case; below ~0.8 confidence, `flag_for_review`.
- Shadow mode first: the agent only records decisions and `events`.

## 5. Exam

Machine-readable expectations per case, a script that runs the cases and compares decisions
and database changes, evals in CI (cases 1, 2, 8 first).

## 6. Schedule

Polling on a schedule and on demand (`POST /poll`) with protection against two runs at once;
a service in docker-compose.

## 7. Export

Plain code, no LLM: a small outbox with retries of transient errors (1 / 5 / 30 min),
idempotent: Drive (files, dedup `case_id + sha256`), HubSpot, Sheets and the summary by
`case_id`, emails a human approved by `outbox.id` (into the case's thread, recipient from the
thread).

## 8. Gmail adapter

`GmailSource`: dedicated mailbox, the Spam folder once an hour, labels `processed`,
`ignored`, `needs-review`, Message-ID of our sent emails.

## 9. MCP server

A thin MCP wrapper over the same API for other clients: an underwriter in Claude Desktop or
Copilot, a summary agent, the client's systems. The intake agent does not go through it.

## 10. Remaining cases

Each of the 26 intake cases gets an email, expectations, an eval in CI and a code change if
needed. Case 10 (new company in an old thread) and case 22 (instructions inside an email) are
required.

## Later

PDF parsing (pdfplumber, scans to Claude), classification and extraction, package checks in
code (balance reconciliation, `Decimal`), company name confirmation, follow-up drafts,
leaving shadow mode, README and demo video. These are split into steps when we get there.
