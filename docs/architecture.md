# Architecture review

An English summary of the architecture review of 5 December 2026, which compared
[pipeline.png](pipeline.png) with open-source projects, vendor docs and engineering blogs.
"Found" is what the sources say; "Conclusion" is the assessment. Vendor blogs (Heron,
Ocrolus, MoneyThumb, Inscribe) are marketing: their accuracy figures are not verified.

Two points of the review are superseded by later [decisions](decisions.md): state lives in
PostgreSQL 16, not SQLite (D2), and Gmail intake uses a dedicated mailbox without an `intake`
label (D5). Since 6 December 2026 sections 1 and 6 (a pipeline run by our own step engine)
are superseded by D11–D16: a code filter plus an agent with tools over our API, and plain
export code with an outbox. In section 7 a thread match is now only a candidate case (D13),
and in section 8 the agent has tools, but only ours over the API and none that sends
anything out (D11). The rest stands; its gap list became decision D8 and the [roadmap](roadmap.md).

![Pipeline](pipeline.png)

The diagram source is [pipeline.excalidraw](pipeline.excalidraw) (open it at excalidraw.com).

## Verdict

The design matches how such systems are built in practice: a deterministic pipeline of steps
(not an agent that decides), the LLM only for classification and schema extraction, money
and rules computed by code, a human approving everything that goes out, state in one
database with an outbox.

Gaps to close before the demo:

1. No **balance reconciliation as a gate on extraction quality** (opening + transactions =
   closing). It is the cheapest and most convincing defence against silent LLM errors.
2. **Page numbers returned by Claude are not checked.** Code must verify that the value is
   really in the text of that page.
3. **pdfplumber cannot read scans.** Pages without a text layer need to go to Claude as PDF.
4. **No eval set** with per-field metrics; a finance company asks about this first.
5. **No explicit prompt-injection defence** for inbound email and PDFs (human-in-the-loop
   covers part of it; say so out loud).
6. **No confidence or routing to manual review** beyond "complete / missing".

## 1. A pipeline, not an agent

**Found.** Anthropic separates workflows (predefined code paths) from agents and advises
starting with the simplest option
([Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)).
Inscribe uses Haiku for fast bulk steps, Sonnet for cross-document analysis, own ML for pixel
forensics, and sends hard cases to a human
([AWS](https://aws.amazon.com/blogs/machine-learning/how-inscribe-uses-amazon-bedrock-to-stop-document-fraud-in-seconds),
[Anthropic](https://claude.com/customers/inscribe)). Unstract (open-source IDP) defines
extraction schemas by prompts, runs on Celery + RabbitMQ + Postgres, and has HITL review
([README](https://github.com/Zipstack/unstract)).

**Conclusion.** Our pipeline is a workflow in Anthropic's terms, which is right where
reproducibility and audit matter. The core/`packs/` split matches how IDP platforms separate
the engine from projects with schemas. Consider a model per step: Haiku for `classify`,
Sonnet/Opus for `extract`.

## 2. Parsing: pdfplumber vs Claude reading the PDF

**Found.** The Claude API accepts PDFs directly: each page becomes an image plus extracted
text, about 1,500–3,000 text tokens per page plus up to 1,568 image tokens, up to 100 pages
per request below 1M context
([PDF support](https://platform.claude.com/docs/en/build-with-claude/pdf-support)).
MoneyThumb argues for deterministic parsing: a traceable number beats one you must trust;
OCR only for scans ([post](https://www.moneythumb.com/?p=159651)). The AI-BAAM paper found
template extraction on known statement formats exact and free, with poor transfer to new
formats ([arXiv 2510.16066](https://arxiv.org/pdf/2510.16066.pdf)).

**Conclusion.** The hybrid (pdfplumber for text and tables, Claude for classification and
schema filling) is sound and leaves a text layer to verify against. But:
- A page with fewer than N characters must go to Claude as a `document` (vision), otherwise
  Claude gets empty context. 10–20 lines of code.
- Do not push statement transactions through the LLM line by line when pdfplumber gets the
  table: code parses the table, the LLM labels only the header (bank, account, period,
  balances) and unclear counterparties.

## 3. Extraction by JSON schema with page numbers

**Found.** Claude has structured outputs
([docs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)) and
citations with `page_location`, but **the two are incompatible**: enabling both returns 400
([citations](https://platform.claude.com/docs/en/build-with-claude/citations)). LlamaExtract
returns page, verbatim snippet and bounding box per field plus a confidence that, by its own
docs, needs validation on your documents
([docs](https://developers.llamaindex.ai/python/cloud/llamaextract/features/extensions)).

**Conclusion.** A page number in the JSON is the model's claim, not evidence. Each field
gets `page` and `source_text` (verbatim quote); code checks that the normalized quote occurs
in that page's pdfplumber text and that the value follows from the quote. Otherwise the field
is `unverified` and goes to review. This is a cheap citation check that works with strict
schemas; no separate citations call is needed.

## 4. Checks in code: revenue, other MCAs, reconciliation

**Found.** Reconciling opening + transactions = closing is the main test of LLM statement
extraction; even top models pass first time only about 85% of the time, and wrong results
look just as clean. Recipe: `Decimal`, one retry telling the model the exact difference,
then "not reconciled" and a human
([DEV](https://dev.to/poskono_99425db14ac67774/why-chatgpt-will-silently-lie-about-your-bank-statement-and-how-to-catch-it-13mb)).
LlamaIndex: reconciliation misses equal missing debits and credits; typical errors are tables
split across pages, repeated headers and summary blocks; do not blindly drop "duplicate"
rows ([post](https://www.llamaindex.ai/agents/bank-statement-extraction-with-llamaparse-complete-transactions-reconciliation-and-source-evidence)).
Inscribe catches MCA debits with configurable rules on category, merchant, processor, amount
and period ([post](https://www.inscribe.ai/blog/how-to-use-configurable-transaction-and-balance-insights-to-detect-high-risk-applicants)).
Heron and Ocrolus build on true revenue, NSF days and human-in-the-loop flags
([Heron](https://www.herondata.io/blog/pdf-bank-statements-into-pnl-in-seconds),
[Ocrolus](https://www.ocrolus.com/blog/automating-bank-statement-analysis/)).

**Conclusion.** "Money is computed by code" matches practice. Add:
- Reconciliation as an **extraction quality gate** per statement and per month, one
  automatic retry, then human review; plus period continuity (end of month N = start of
  N+1) and missing months, which is also part of completeness.
- Other-MCA detection by rules in `packs/mca/` (recurring debits of one amount, daily or
  weekly, a dictionary of known funders); the LLM only classifies unclear counterparties.
- The LlamaIndex failure cases (table split across pages, repeated header, legitimate equal
  payments) go into the synthetic packages.

## 5. Confidence and human review

**Conclusion.** Introduce case status `needs_review` with reasons (reconciliation failed,
field without a verified quote, low classification certainty, several accounts or owners),
shown in the morning digest and `/cases`. Do not trust the model's self-reported confidence
as a number; build "confidence" from code checks (reconciled, quote found, schema valid).

## 6. Durable workflow

**Found.** DBOS: durable workflows as a library on Postgres, one row per step checkpoint,
recovery from a given step; Temporal needs a separate orchestrator
([DBOS vs Temporal](https://docs.dbos.dev/explanations/comparing-temporal)). Reliable HubSpot
sync: outbox instead of dual writes, idempotent workers, row claiming with a lease
(SKIP LOCKED), error classes 429/423/5xx, a reconciler cron
([post](https://daily.dev/posts/reliable-hubspot-sync-with-outbox-and-qstash-pc55isbcg)).

**Conclusion.** `steps/events/outbox` with retries 1/5/30 min and stuck-step recovery is a
home-made DBOS, which is right for the demo; in production it would be DBOS on Postgres or
Temporal behind the same step interface. (The review assumed SQLite; with PostgreSQL, per
D2, the WAL and `busy_timeout` advice no longer applies.) In the implementation:
- Recover stuck steps by an **expiring lease** (`locked_until`), and claim atomically
  (`FOR UPDATE SKIP LOCKED`, or `UPDATE ... WHERE status='pending' ... RETURNING`).
- Retry only transient errors (429, 5xx, timeouts); 4xx and validation errors go straight to
  `failed` + `needs_review`.
- An idempotency key on every external call (HubSpot upsert by `case_id`, Sheets row by
  `case_id`, email by `outbox.id`). Sending email is the one step that cannot be safely
  repeated: it needs `sending` → `sent` and a check in Gmail before any retry.

## 7. Gmail: intake and replying in the same thread

**Found.** Google recommends one full sync, then partial sync through `history.list` from a
stored `historyId` (404 when it is too old, then full sync again), and push via watch +
Pub/Sub instead of polling ([sync](https://developers.google.com/gmail/api/guides/sync),
[push](https://developers.google.com/gmail/api/guides/push)). To reply into an existing
thread set `threadId`, `References` and `In-Reply-To`, and keep the subject
([threads](https://developers.google.com/gmail/api/guides/threads)).

**Conclusion.** Polling is fine for the demo, `historyId` and push are the production option.
(The review suggested polling `label:intake`; D5 replaced that with a dedicated mailbox that
the service reads in full.) A client's reply links to the case by `threadId`, not by subject
or sender. Forgetting `In-Reply-To`/`References` sends the follow-up as a new thread.

## 8. Security: prompt injection through email and PDFs

**Found.** Real attacks on LLM email agents through message content
([arXiv 2507.02699](https://arxiv.org/pdf/2507.02699),
[Barracuda](https://blog.barracuda.com/2026/10/23/indirect-prompt-injection-email-ai-assistants)).
Recommended layers: deterministic limits outside the model (who can be emailed, no send tool
in read-only steps), drafts plus a human sending, an audit log
([Nylas](https://cli.nylas.com/guides/email-prompt-injection-defense)).

**Conclusion.** The main parts are in place: the LLM has no tools and sending needs
`/approve`. Add: the recipient comes from code, document text goes into prompts inside
explicit tags as data, and a `suspicious_instructions` flag in the schema is shown on the
approval card. One line about this in the README carries weight with a finance company.

## 9. Eval set

**Found.** AWS on evaluating key information extraction: per-field F1, format-aware
comparison of numbers and dates, field weights by business importance, cost and latency per
1,000 pages ([post](https://aws.amazon.com/blogs/machine-learning/document-intelligence-evolved-building-and-evaluating-kie-solutions-that-scale));
[ExtractBench](https://www.llamaindex.ai/blog/introducing-extractbench);
[doceval](https://pypi.org/project/doceval/).

**Conclusion.** Turn the synthetic packages into a real eval: expected JSON per package
(document types, fields, package verdict, MCAs found), `make eval`, accuracy per field and
document type, cost per case. Include bad cases: scan without text, missing month, table
split across pages, another MCA, email with an injection. An eval table in the demo is worth
more than any feature from stages 8–11.

## 10. What we do like others (keep)

| Our decision | Same elsewhere |
|---|---|
| Fixed-step workflow, LLM as a function | Anthropic "Building effective agents", Inscribe |
| Extraction by JSON schema | Claude structured outputs, LlamaExtract, Unstract |
| Money and rules in code | MoneyThumb, Heron, Inscribe MCA rules |
| Human approves outgoing | Ocrolus, Unstract HITL, Nylas |
| Outbox + idempotent CRM sync | HubSpot outbox pattern, DBOS |
| State in one database, no orchestrator | DBOS |
| Core + domain packs | Unstract / LlamaExtract projects with schemas |

## 11. Changes by priority

1. Reconciliation and period continuity as a gate; one retry with the difference, then
   `needs_review`.
2. `page` + `source_text` in the schema; code verifies quotes against pdfplumber text.
3. Claude PDF/vision fallback for pages without a text layer.
4. `needs_review` with reasons; confidence from checks, not self-report.
5. Eval set with expected data and an accuracy/cost report.
6. Leases, error classes for retries, a special protocol for sending email.
7. Replies linked by `threadId`; correct reply headers.
8. Explicit prompt-injection measures and a README line about them.
9. Different models per step (Haiku for `classify`) and cost per case.

## Not found

No open project does exactly "Gmail → MCA package → check → follow-up → CRM". The closest are
Unstract (general IDP), [gmail-processor](https://github.com/ahochsteger/gmail-processor)
(rules for mail and attachments in Apps Script) and small personal statement analysers
without MCA logic. Vendors do not disclose their internals. An open, carefully built
reference stands out in a niche held by commercial products.
