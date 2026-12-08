# filter/14: a vacation reply with only Auto-Submitted is noise

Priya's vacation reply carries only `Auto-Submitted: auto-replied`; `In-Reply-To` names an email of ours that is in no table.

What it checks in the filter:

- In-Reply-To names an email of ours that is in no table: no candidate, so noise_received has no case.

Files, in order:

1. `01_vacation_reply.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`)

After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: Sisimai `rfc3834-01.eml`; RFC 3834 §7. Licenses: Sisimai set-of-emails: BSD 2-Clause; RFC examples: IETF Trust.
