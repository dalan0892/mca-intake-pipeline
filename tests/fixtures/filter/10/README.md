# filter/10: a delivery report nested in multipart/mixed is not noise

A Domino server returns an email of ours: `multipart/mixed` holding `multipart/report; report-type=delivery-status` with `message/delivery-status` and `message/rfc822`; `Auto-Submitted: auto-replied` on the outer email.

What it checks in the filter:

- The delivery-status part is two levels down (mixed, then report): found at any depth.
- `Auto-Submitted: auto-replied` on the outer email would make it noise otherwise.

Files, in order:

1. `01_bounce_nested.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_bounce_nested.eml`: agent

After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: Sisimai `lhost-domino-03.eml`; `Auto-Submitted` is ours. License: Sisimai set-of-emails: BSD 2-Clause.
