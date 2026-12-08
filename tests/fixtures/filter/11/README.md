# filter/11: an auto-reply with a PDF is not noise

Priya's Exchange auto-reply (`Auto-Submitted: auto-replied`, `X-Auto-Response-Suppress: All`) carries a PDF with the office's holiday hours.

What it checks in the filter:

- Auto-Submitted and X-Auto-Response-Suppress mark an auto-reply, but an email with attachments is never noise.
- In-Reply-To names an email of ours that is in no table: no candidate case.

Files, in order:

1. `01_auto_reply_with_pdf.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_auto_reply_with_pdf.eml`: agent

After: inbound rows: 1, attachment rows: 1, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: Sisimai `rfc3834-06.eml`; RFC 3834 §5; the PDF part is ours. Licenses: Sisimai set-of-emails: BSD 2-Clause; RFC examples: IETF Trust.
