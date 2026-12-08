# filter/08: a delivery report with Auto-Submitted is not noise

Our mail server returns an email of ours as undeliverable: `multipart/report; report-type=delivery-status` with a notification, `message/delivery-status` and `text/rfc822-headers`; `Auto-Submitted: auto-replied`; no attachments.

What it checks in the filter:

- `Auto-Submitted: auto-replied` alone would make it noise; multipart/report with report-type=delivery-status overrides it.
- The returned headers sit in a text/rfc822-headers part; their Message-ID is not the email's and gives no candidate.

Files, in order:

1. `01_bounce_delivery_status.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_bounce_delivery_status.eml`: agent

After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: Sisimai `lhost-postfix-09.eml`; RFC 3464 appendix E; RFC 6522. Licenses: Sisimai set-of-emails: BSD 2-Clause; RFC examples: IETF Trust.
