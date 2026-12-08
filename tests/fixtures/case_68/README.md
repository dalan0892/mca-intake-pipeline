# Case 68. Filter: an iCloud vacation reply is noise

Jenna's iCloud vacation reply: `X-Apple-Action: VACATION`, `X-Apple-Criteria`, `X-Apple-UUID`; no `Auto-Submitted`, no `X-Autoreply`.

Before: an empty database.

Expected: run 1, `01_icloud_vacation_reply.eml`: noise (`X-Apple-Action: VACATION`). After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- iCloud marks its vacation reply only by `X-Apple-Action: VACATION` and X-Apple-Criteria; no Auto-Submitted, no X-Autoreply.

Template: Sisimai `rfc3834-03.eml`.
