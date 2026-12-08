# filter/01: a new submission with two PDFs goes to the agent

Priya Raman (Northlake Capital Advisors, Outlook) sends a new submission for Pelham Bay Bakery Inc: `multipart/mixed` with text and html and two PDFs (application, November statement). No `In-Reply-To`, no `References`.

What it checks in the filter:

- No In-Reply-To or References: no candidate case; the sender never makes one.
- Both PDFs become inbound_attachments rows in their order; no documents, the agent does not run.

Files, in order:

1. `01_new_submission.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_new_submission.eml`: agent

After: inbound rows: 1, attachment rows: 2, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: MimeKit `simple-multipart.eml`, CPython `msg_15.txt` (mixed, alternative, attachments); Outlook headers (`Thread-Topic`, `Thread-Index`, `X-MS-Has-Attach`) after Sisimai `lhost-office365-08.eml`. Licenses: CPython test data: PSF License 2.0; Sisimai set-of-emails: BSD 2-Clause; MimeKit test data: MIT.
