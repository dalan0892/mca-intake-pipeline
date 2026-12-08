# filter/27: an iCloud vacation reply is noise

Jenna's iCloud vacation reply: `X-Apple-Action: VACATION`, `X-Apple-Criteria`, `X-Apple-UUID`; no `Auto-Submitted`, no `X-Autoreply`.

What it checks in the filter:

- iCloud marks its vacation reply only by `X-Apple-Action: VACATION` and X-Apple-Criteria; no Auto-Submitted, no X-Autoreply.

Files, in order:

1. `01_icloud_vacation_reply.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_icloud_vacation_reply.eml`: noise (`X-Apple-Action: VACATION`)

After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: Sisimai `rfc3834-03.eml`. License: Sisimai set-of-emails: BSD 2-Clause.
