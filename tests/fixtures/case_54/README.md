# Case 54. Filter: a vacation reply with only Auto-Submitted is noise

Priya's vacation reply carries only `Auto-Submitted: auto-replied`; `In-Reply-To` names an email of ours that is in no table.

Before: an empty database.

Expected: run 1, `01_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`). After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- In-Reply-To names an email of ours that is in no table: no candidate, so noise_received has no case.

Template: Sisimai `rfc3834-01.eml`; RFC 3834 §7.
