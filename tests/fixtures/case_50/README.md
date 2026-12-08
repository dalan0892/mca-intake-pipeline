# Case 50. Filter: a delivery report nested in multipart/mixed is not noise

A Domino server returns an email of ours: `multipart/mixed` holding `multipart/report; report-type=delivery-status` with `message/delivery-status` and `message/rfc822`; `Auto-Submitted: auto-replied` on the outer email.

Before: an empty database.

Expected: run 1, `01_bounce_nested.eml`: agent. After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The delivery-status part is two levels down (mixed, then report): found at any depth.
- `Auto-Submitted: auto-replied` on the outer email would make it noise otherwise.

Template: Sisimai `lhost-domino-03.eml`; `Auto-Submitted` is ours.
