# Architecture

How Funding Intake Copilot is built. Parts marked *not built* are the target design. The
rules for working on it are in [AGENTS.md](../AGENTS.md).

## Flow of one email

```
Source (folder of .eml, Gmail) -> code filter -> duplicate / noise: recorded, no LLM
                                     |
                                     +-> the rest (+ candidate case) -> agent -> tools -> FastAPI -> Postgres
confidence < 0.8 or a flag -> a human                      export code (outbox) <-+
                                     Drive, HubSpot, Sheets, summary, approved emails
```

1. A **source** yields new emails as `InboundItem`s.
2. The **API** stores each one, after its raw email and attachments are in the file storage;
   a duplicate is recognised and stored nowhere.
3. The **code filter** settles duplicates and noise without an LLM.
4. The **agent** reads every other email and records a decision through the API: link to a
   case, new case, or noise. Unsure decisions become flags for a human.
5. **Export code** sends finished cases out and sends emails a human approved.

## Components

| Component | Where | Status |
|---|---|---|
| Settings | `src/mca_intake/config.py` | built |
| Types dictionary and event payload schema | `src/mca_intake/domain.py` | built |
| Schema and migrations | `src/mca_intake/db/`, `migrations/` | built |
| `Source` interface, `FolderSource` | `src/mca_intake/adapters/` | built |
| Intake rules (services: inbound, cases, decisions, events) | `src/mca_intake/services/` | built |
| API keys per role (`filter`, `agent`, `human`) | `src/mca_intake/api/auth.py`, `src/mca_intake/config.py` | built |
| Inbound email API (`POST /inbound`, `GET /inbound/new`, `GET /inbound/{id}`) | `src/mca_intake/api/inbound.py`, `src/mca_intake/services/inbound.py` | built |
| File storage (`PUT /blobs/{sha256}`, `GET /blobs/{sha256}`) | `src/mca_intake/api/blobs.py`, `src/mca_intake/services/blobs.py` | built |
| Candidate cases (`GET /inbound/{id}/candidates`, `GET /cases?company=`) | `src/mca_intake/api/cases.py`, `src/mca_intake/services/cases.py` | built |
| Exam format and fixtures | `tests/fixtures/`, `tests/exam/` | built for cases 1, 2, 8, 10, 18, 22 and the filter exam cases in `tests/fixtures/filter/` |
| Decisions and flags (`POST /inbound/{id}/decision`, `POST /flags`) | `src/mca_intake/api/decisions.py`, `src/mca_intake/services/decisions.py` | built |
| Case detail (`GET /cases/{id}`) | `src/mca_intake/api/cases.py`, `src/mca_intake/services/cases.py` | built |
| Code filter, intake API client | `src/mca_intake/core/filter.py`, `src/mca_intake/adapters/intake_api.py` | built |
| Agent and its tools | `src/mca_intake/core/` | not built |
| Exam script and evals in CI | `tests/exam/` | not built |
| Polling on a schedule and `POST /poll` | | not built |
| Export outbox (Drive, HubSpot, Sheets, summary, emails) | | not built |
| `GmailSource` | `src/mca_intake/adapters/` | not built |
| MCP server for other clients | | not built |
| PDF parsing, classification, extraction, package checks | `packs/` + core | not built |

## Sources

- The core knows one interface, `Source.fetch_new()`, yielding `InboundItem`: `source`,
  `external_id`, `thread_key`, `sender`, `body`, `attachments`, `received_at` and the email
  headers (`Message-ID`, `In-Reply-To`, `References`), and `raw`: the bytes of the email as
  the source read them (empty for a source without a raw email; `raw_sha256` is then `None`).
  An event the source cannot turn into
  an item comes as a `SourceReject` in its place (`source`, `external_id` such as the file
  name, `reason` such as `malformed_email`; no content), and the read goes on.
- `FolderSource` reads a folder of `.eml` files: `external_id` is the Message-ID, or
  `sha256:<hex>` of the file when there is no valid one; `thread_key` comes from the References
  chain; `raw` is the file's bytes. A file without email headers gives a `SourceReject` (`malformed_email`). Every item
  fits the contract of `POST /inbound`:
  - a bare Message-ID (`local@domain`: no angle brackets, whitespace or NUL) is wrapped as
    `<local@domain>`, so two deliveries of one email share a key;
  - a Message-ID is valid when it is one `<...>` without whitespace (`^<[^<>\s]+>$`) of at most
    998 bytes in UTF-8; an invalid one is left out, and so is each invalid id of `In-Reply-To`
    and `References` (the valid ones keep their order; ids are never joined across
    whitespace);
  - a header the standard library cannot parse keeps its raw text in `headers`; an unreadable
    `From` gives an empty `sender`, and an unreadable `Date`, or one outside years 1 to 9999
    in UTC, gives the file time;
  - fields are cut to the contract's limits: `subject` 10 000 characters, a `sender` over 320
    characters is left empty, a header name over 255 characters drops the header, a header
    value is cut to 100 000 characters, the first 1000 headers, the first 500 `References`,
    the first 200 attachments, a file name cut to 255 characters keeping an extension of up to
    16 characters, `content_type` 255 characters;
  - NUL (U+0000) is removed from every text field;
  - an image (`image/*`) the email's HTML shows by its `Content-ID` (`cid:...` in a `src`,
    `background` or `poster` attribute or a CSS `url()`; HTML character references and `%XX`
    decoded, case-sensitive), such as a logo in a signature, is not an attachment unless its
    disposition is `attachment`, even when it has a file name; `cid:` text elsewhere in the
    HTML does not count.
  - an attached email (`message/rfc822`) is one attachment, not unpacked, whose content is the
    exact bytes of the part's body in the file (line ends, headers and their order as they
    stand); when its place in the file is not certain, it is written out again from its parsed
    form, and those bytes can differ from the file;
  - a returned email or its headers (`message/rfc822`, `message/global`,
    `text/rfc822-headers`, `message/global-headers`) anywhere inside a `multipart/report`,
    whatever its `report-type` and however deep the report sits, is not an attachment.
- `GmailSource` reads all mail of a mailbox dedicated to intake, and its Spam folder once an
  hour. The service classifies every email itself and sets the labels `processed`,
  `ignored` and `needs-review`.
- A web form, a Drive upload or a webhook are further adapters. Nothing outside `adapters/`
  depends on a specific source.

## API rules

The API is the only writer to the database. Its rules live in `src/mca_intake/services/`, apart
from HTTP:

- A service is a function with the session as its first parameter; the author of a decision or
  a flag is an explicit keyword parameter `actor` (a `Role`), which sets the confidence
  threshold (it applies to an agent) and the author written to the flag and the event. The
  routers pass the role of the request's API key; request bodies carry no author.
- A service never commits and raises only project exceptions (`NotFoundError`,
  `ConflictError`, `ExternalIdConflictError`, `ValidationFailed`, `PayloadTooLarge`,
  `StorageUnavailable`). The routers in `api/` only parse the request, call a service, commit
  and answer; one exception handler in `api/app.py` answers 404, 409, 422, 413 or 503 with the
  exception's message as `detail` and rolls the request's session back, so a failed call
  leaves nothing in the database.
- `services/events.py` (`record_event`) is the only place that writes an event. The event
  type follows from the payload's class (the reverse of `EVENT_PAYLOADS`); `DecisionPayload`
  serves both `case_linked` and `noise_received`, so the type is named there. A type that does
  not fit the payload is a `ValueError` and nothing is written.
- Requests that PostgreSQL could not store or read back are a 422 (a pydantic validation
  error) and write nothing: a `received_at` outside 0001-01-01T00:00:00Z to
  9999-12-31T23:59:59Z once converted to UTC, and NUL (U+0000) in any text of an email, of a
  decision (`reason`, `company`, `flag_kind`) or of a flag (`kind`, `reason`).

### API keys and roles

Every route but `GET /health` needs a key: `Authorization: Bearer <key>`. Each role has one
static key in `.env`: `API_KEY_FILTER`, `API_KEY_AGENT`, `API_KEY_HUMAN` (`make keys` prints a
new set; a key has at least 32 characters, the three differ, an empty one means the role
cannot call the API). A key is rotated by changing `.env` and recreating the API container (`make up`, which
recreates a container whose environment changed; a plain restart keeps the old keys), then
checking that the new key is accepted and the old one gets 401.

- `api/auth.py` compares the token with every configured key with `hmac.compare_digest`; a
  header longer than 1000 characters is refused without comparing.
- A missing header, another scheme, an empty or unknown key: 401
  `{"detail": "missing or invalid API key"}` with `WWW-Authenticate: Bearer`.
- A role outside the matrix: 403 `{"detail": "role <role> may not <action>"}`, for example
  `role agent may not store emails`, `role filter may not record a link decision`,
  `role filter may not raise flags`.
- Both are decided before any database access and write nothing. They are logged as a
  warning with the method, the path and (for 403) the role, never the key or the header.
- The role of the key is the author: `decided_by` in the decision's event, `created_by` of a
  flag and its event. A body that names an author (`decided_by`, `created_by`) is a 422.
- With the agent's key a `link` or `new_case` needs `confidence >= 0.8`, else 422
  (`an agent's <kind> needs confidence >= 0.8`) and nothing is written; a human's key has
  no threshold.
- An agent's `noise` is recorded as a `flag` decision for a human: a hard flag of kind
  `agent_noise` on the email, which stays out of any case, and a `flag_raised` event. When
  the request names a case, the flag carries that case too, so it blocks the case's outgoing
  work; the API has no route to clear a flag yet. Noise from the filter or a human is recorded as noise. A flag
  decision or `POST /flags` with kind `agent_noise` from a caller is refused (422): the kind is
  kept for an agent's noise.

| Route | filter | agent | human |
|---|---|---|---|
| `POST /inbound` | yes | no | yes |
| `GET /inbound/new`, `GET /inbound/{id}`, `GET /inbound/{id}/candidates`, `GET /cases`, `GET /cases/{id}` | yes | yes | yes |
| `POST /inbound/{id}/decision` with `kind=noise` | yes | yes | yes |
| `POST /inbound/{id}/decision` with `kind=link`, `new_case` or `flag` | no | yes | yes |
| `POST /flags` | no | yes | yes |
| `PUT /blobs/{sha256}` | yes | no | no |
| `GET /blobs/{sha256}` | no | yes | yes |

The filter and the agent call the API through `IntakeApiClient`
(`intake_api_client(base_url, api_key)`), each with its own role's key; the human key
belongs only to a person.

### Rules

- **Dedup of emails** by Message-ID across the whole database (one email can reach two
  mailboxes), otherwise by `(source, external_id)`. A duplicate writes nothing; the API
  answers `duplicate: true`.
- **Raw email file check.** `POST /inbound` with a `raw_sha256` whose file is not in the file
  storage gives 422 and writes nothing (no email, no event); the check comes before the
  duplicate lookup, so a duplicate with a missing file is refused too. A disk error during the
  check gives 503 (`StorageUnavailable`, transient). Without `raw_sha256` nothing is checked.
  Attachment files are not checked.
- **Candidate cases** for an email (`GET /inbound/{id}/candidates`), read-only: by the
  Message-ID of our own sent emails (`outbox.message_id_header`), by References to an email
  of a case, and by a thread of the same source. One row per case with its strongest link,
  ordered by link strength, open cases before closed, newer first; closed cases come back
  with `open=false`. Candidates are never a verdict, and the sender never makes a case a
  candidate.
- **Cases by company** (`GET /cases?company=`): exact match ignoring case and extra spaces.
- **Decisions** (link / new case / noise) check that the case is open: a closed case gives
  409. Every decision is written to `events`.
- **Files** are deduplicated by `case_id + sha256`.
- **File storage.** Raw emails and attachments are kept in a folder on disk (`BLOB_DIR`; in
  docker the `blobs` volume), each named by the sha256 of its bytes under `ab/cd/<sha256>`, so
  identical files are stored once. `services/blobs.py` (`BlobStore`) is the only code that
  touches the folder; another store (S3, say) replaces it without touching the rest.
  - `PUT /blobs/{sha256}`: the body is the raw bytes. 201 when written, 200 when the file was
    already stored (nothing is written). 422 when the path is not 64 lowercase hex digits or
    the bytes have another sha256; 413 when `Content-Length` or the bytes actually sent exceed
    `BLOB_MAX_BYTES` (25 MiB; the body is read only up to the limit); 503 when the disk cannot
    be written (`StorageUnavailable`, transient). A write goes to a temporary file in the same
    folder and is renamed into place, so concurrent uploads of one file both succeed and leave
    one file. An upload writes no event.
  - `GET /blobs/{sha256}`: the bytes as `application/octet-stream`; 404 when unknown.
  - `inbound_items.raw_sha256` names the raw email of a stored email (`null` for a source
    without one). `POST /inbound` checks, at the time of the request, that the raw email file
    is in the storage, and stores the email only then (422 otherwise). The check does not
    follow a file removed from the storage later. The filter uploads every file, attachments
    included, before `POST /inbound`.
  - Error details, logs and exception messages name a file only by its sha256, never its
    content.
- **Idempotency:** a repeated call never creates anything twice.

## Code filter

Before storing an email, the filter uploads its raw email (when it has one) and each
attachment with `PUT /blobs/{sha256}`; only then does it call `POST /inbound`.

Decides on its own only:

- duplicates (Message-ID);
- noise: auto-replies by headers such as `Auto-Submitted`, `X-Autoreply`, `Precedence`;
  Outlook automatic replies (`X-Auto-Response-Suppress`, any value, with a subject that starts
  with `Automatic reply:` after leading spaces; the header alone is not a signal, as Exchange
  sets it on ordinary emails too); iCloud vacation replies (`X-Apple-Action: VACATION`; other
  values are not a signal); read receipts (`multipart/report` with
  `report-type=disposition-notification`, noise even with a candidate case, reason
  `Content-Type: multipart/report; report-type=disposition-notification` without the other
  parameters); and mailings (`List-Id`, `List-Unsubscribe`, `Precedence: bulk | junk | list`)
  when no case is a candidate. The reason lists the signal headers as `Name: value` in header
  order.

An email with attachments is never noise, and neither is a delivery report of our email:
`multipart/report` with `report-type=delivery-status`, or any multipart email with a
`message/delivery-status` part, at any depth, whatever its `report-type`. A read receipt
(`report-type=disposition-notification`) is not a delivery report. Header names, types,
parameters, the `X-Apple-Action` value and the subject prefix are compared ignoring case.

The noise signals are one table in `core/noise_signals.py`, one named row per signal; the first
row that matches a header gives its label. Adding a noise signal is one row in
`core/noise_signals.py` and its test.

A thread or References match only gives a candidate case for the agent, because a broker
can send a new company into an old thread.

An email the API already has is compared with the stored one (`GET /inbound/{id}`). When the
stored email has a decision, the email is a duplicate. When it has none and the email is the
same (a rerun after a crash between storing and recording noise), it is checked for noise like
a new one. It is the same when both have a raw email and the raw sha256s are equal; when either
has none, when the headers are equal in names, values and order and the attachment sha256s are
equal in order. Otherwise it is a copy (the same Message-ID or source key, another raw email,
or other headers or attachments): a
copy never decides for the original and goes to the agent with its candidates, whatever its
own headers say.

### Quarantine

One bad email never stops the intake. Failures are of two kinds:

- **Permanent** (`PermanentError`): this email is never accepted as it is. A `SourceReject`
  from the source, or `ApiRejected` from the API client (409, 413 or 422 on any call for the
  email, its file uploads included). The filter sets the email aside as `rejected` with a
  reason code (`malformed_email`, `api_rejected_409`, `api_rejected_413`, `api_rejected_422`) and goes on with the next one.
  The filter writes nothing more for it. When the refusal is the answer to an upload or to
  `POST /inbound`, the email is not stored; when a later call is refused (for example a 409 because a decision was
  already recorded), the stored email stays as the API left it: decided, or still undecided
  and listed by `GET /inbound/new`. A rejected email is tried again on every run, and the
  result and the log carry no inbound id for it.
- **Transient** (`TransientError`): `ApiUnavailable` from the API client (network error,
  timeout, 429, 5xx). The run stops; the emails before it are done, and the next run picks up
  the rest without creating anything twice.

Any other API error (400, 401, 403, 404 ...) is a fault of the configuration or the code: the
run stops with `IntakeApiError`. Error messages hold the method, the path, the status and the
`external_id`, never the email.

The filter logs one line per email: the outcome, `external_id`, `inbound_item_id` and, for a
rejected email, the reason code; never headers, subject, body or sender.

## Agent

- Anthropic SDK tool runner; one email per run; `max_turns`; a fixed model.
- Tools, thin wrappers over the API called from code: `list_new_emails`, `get_email`,
  `find_case`, `record_decision`, `flag_for_review`. No tool sends anything out or writes to
  the database directly.
- Email text is passed as data inside explicit tags; instructions inside it are ignored.
- With a candidate case the agent confirms the company is the same. If not, or below ~0.8
  confidence, it raises a flag and the email stays out of the case.
- Shadow mode: the agent records decisions and `events` only, until the owner switches it on
  for real. Every decision of the filter and the agent goes to `events`.

## Flags and review

`case_flags` holds what a human must decide. A **hard** flag blocks anything going out for
its case; document processing continues. A **soft** flag (for example "possible duplicate")
blocks follow-up requests. A flag can point to an email without a case. Cases are never
merged.

## Export

Plain code, no LLM. An outbox with retries of transient errors only (429, 5xx, timeouts) at
1 / 5 / 30 minutes; a manual retry resets the attempts. Every external call is idempotent:
Drive files by `case_id + sha256`, HubSpot and Sheets by `case_id`, emails by `outbox.id`.

Outgoing emails: code creates a draft; it can be sent only after a human approves it
(`outbox` has a CHECK that `approved` and `sent` rows have `approved_at`). It goes into the
case's thread with `In-Reply-To` and `References`; the recipient comes from the thread or the
recorded sender, never from model output. If there is no valid address, a human sets it.

## Documents and checks (not built)

- **Parsing:** pdfplumber for text and tables; a page without a text layer goes to Claude as
  a PDF document.
- **Classification and extraction** by JSON schema from the domain pack. Every field carries
  `page` and `source_text`; code checks that the quote is in that page's text, otherwise the
  field is `unverified` and goes to review.
- **Money in code:** revenue, balances and other MCA positions are computed in Python with
  `Decimal`. Balance reconciliation (opening + transactions = closing, per statement and
  month, with month continuity) gates extraction quality: one retry that tells Claude the
  exact difference, then review.
- **Confidence** comes from these checks, not from the model's own estimate.
- **Company name** from the email is a hint; the documents confirm it.

## Domain packs

The core contains no domain logic. Each pack in `packs/` has `doc_types.yaml`,
`schemas/*.json`, `rules.yaml`, `checks.py`, `templates/`, `crm_map.yaml` and `SKILL.md`
(see [packs/README.md](../packs/README.md)). `mca/` is the main pack; `construction/` is a
second one that keeps the core generic.

## Database

PostgreSQL 16, SQLAlchemy 2, psycopg 3, Alembic.

| Table | Holds |
|---|---|
| `cases` | one application: pack, status, source, sender, company name |
| `inbound_items` | every email received, with its headers and `raw_sha256` of its raw email in the file storage; unique Message-ID and `(source, external_id)` |
| `inbound_attachments` | file facts of each email's attachments (name, type, size, sha256) |
| `case_threads` | links between cases and threads; one thread can belong to several cases |
| `case_flags` | flags for a human: kind, severity `soft`/`hard`, author `filter`/`agent`/`human` |
| `documents` | files of a case; unique `case_id + sha256` |
| `events` | every decision and state change, the audit log |
| `outbox` | outgoing work: drafts, approvals, sends; `message_id_header` of our sent emails |

Statuses are strings with CHECK constraints whose values come from the `StrEnum`s of
`src/mca_intake/domain.py`. `events.type` is one of `inbound_received`, `case_created`,
`case_linked`, `noise_received` and `flag_raised` (`EventType`), and each type's payload is
the model `EVENT_PAYLOADS` names for it. `outbox.message_id_header` finds a case by
`References`.

## MCP (not built)

A separate thin wrapper over the same API for other clients. The intake agent does not use it.

## Exam

Each intake case is a folder in `tests/fixtures/` with its `.eml` files and an
`expected.json`: the decisions of the filter and the agent and the expected database rows.
Cases are described by letters (A, B), row counts are compared exactly, fields as a subset.
The filter exam cases in `tests/fixtures/filter/` examine the code filter alone. The format,
the cases and how the emails are generated: [tests/fixtures/README.md](../tests/fixtures/README.md).

CI checks that every `expected.json` is valid and agrees with its emails
(`tests/test_exam_fixtures.py`), and runs the emails of cases 1, 2 and 8 through `FolderSource`,
the code filter and the API on PostgreSQL (`tests/test_filter_cases.py`). The exam script that
runs every case through the whole pipeline and compares the database with `expected.json`, and
the evals in CI, are not built; a green CI says nothing about the agent's decisions.

## Layout

```
AGENTS.md, CLAUDE.md   the rules for agents and people; Claude Code specifics
src/mca_intake/
  config.py       Settings (pydantic-settings) from env and .env, the API keys of the roles;
                  get_settings()
  errors.py       project exceptions: IntakeError and its subclasses (TransientError,
                  PermanentError, ...)
  domain.py       types dictionary: StrEnums of statuses, decisions, roles, flag severities,
                  classifications and event types; the event payload schema (EVENT_PAYLOADS)
  core/           intake logic: filter.py (code filter); agent tools
  adapters/       base.py: Source protocol, InboundItem, SourceReject, Attachment; folder.py:
                  FolderSource; intake_api.py: IntakeApiClient, intake_api_client() (HTTP
                  client of the intake API, with the caller's key), ApiRejected, ApiUnavailable
  db/             models.py (all tables), session.py (get_engine, get_sessionmaker)
  services/       the intake rules, no HTTP: inbound.py (store, list new, read one email),
                  blobs.py (BlobStore: files on disk by sha256 under BLOB_DIR),
                  cases.py (candidates, search by company, case detail), decisions.py
                  (decisions and flags), events.py (record_event); request and answer models
  api/            app.py (create_app(), the service-error handler), auth.py (API keys:
                  current_role, require_role), deps.py (get_session, SessionDep,
                  BlobStoreDep), blobs.py (PUT /blobs/{sha256}, GET /blobs/{sha256}),
                  inbound.py (POST /inbound, GET /inbound/new, GET /inbound/{id}),
                  cases.py (GET /inbound/{id}/candidates, GET /cases?company=, GET /cases/{id}),
                  decisions.py (POST /inbound/{id}/decision, POST /flags)
packs/mca/, packs/construction/   domain packs (configuration, not core code)
migrations/       Alembic env and versions/
tests/            pytest, one file per module; acceptance/ (acceptance tests per step),
                  properties/ (property tests), factories.py (shared test data),
                  fixtures/ (exam emails per case), exam/ (exam format)
scripts/          check_lane.py (CI lane ownership check), check_spec.py (CI approved spec check)
semgrep-rules/    project semgrep rules, each with a test file of the same name
.claude/          settings.json (hooks, denied files), skills/ (project skills)
.github/          workflows (ci.yml; spec-rerun.yml, the Spec check rerun on the owner's issue
                  comment; nightly mutation.yml, properties-nightly.yml), lanes.toml, PR template
docker-compose.yml  db (Postgres 16), migrate (alembic upgrade head), api (with the blobs volume)
```

ruff excludes `.claude/skills/` (`extend-exclude`): its scripts are third-party code, not part of
the package. `packs/mca/SKILL.md` is a domain-pack skill for working with cases through the MCP
server, not a project skill.

Import boundaries (import-linter, `[tool.importlinter]` in `pyproject.toml`): the core does not
import `api`, `db` or `services`; adapters do not import `api`, `db`, `core` or `services`;
`api` and `db` do not import `core` or `adapters`; `db` does not import `api` or `services`;
`services` does not import `api`, `core`, `adapters` or `fastapi`; the routers
(`api/inbound.py`, `api/cases.py`, `api/decisions.py`, `api/blobs.py`) do not import `db` or
`sqlalchemy`; `domain` imports none of `api`, `db`, `core`, `adapters` and `services`.

## Checks

The semgrep rules in `semgrep-rules/` forbid: email or document content and secrets in log
lines (positional, keyword and `extra=` arguments), exception messages and API error details;
`except Exception` whose last statement is not a re-raise; the core or the API importing a
domain pack; a `Decimal` made from a float. Three rules guard code that does not exist yet and
apply once it does: a `Recipient` built anywhere but the export module
(`src/mca_intake/export/recipients.py`), a recipient address taken from model output, and
`float` in money code (`packs/mca/`, `money*.py`). Each rule has a test file next to it
(`# ruleid:` and `# ok:` lines) that `make rules` runs.

Two nightly workflows, also started by hand, are reports, not PR checks:

- `mutation.yml` runs mutmut on the core, the adapters and the service rules (`services/` but
  `inbound.py`) against the tests that need no database and publishes the surviving mutants.
- `properties-nightly.yml` runs the property tests in `tests/properties/` on PostgreSQL with
  the hypothesis profile `nightly` (many more random examples than the derandomized `ci`
  profile of PR checks). A failing example is printed with its reproduction blob and kept in
  the hypothesis example database between runs. Locally, with `make db`:
  `REQUIRE_DB=1 HYPOTHESIS_PROFILE=nightly pytest tests/properties`.

The pre-commit hooks run ruff and gitleaks on every commit; `make secrets` and CI ignore inline
`gitleaks:allow` comments.
