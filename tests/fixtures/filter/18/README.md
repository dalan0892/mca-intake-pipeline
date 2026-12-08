# filter/18: a read receipt is noise

Priya's Outlook sends a read receipt: `multipart/report; report-type=disposition-notification` with `message/disposition-notification` (`Reporting-UA`, `Original-Message-ID`, `Disposition`); no `Auto-Submitted`.

What it checks in the filter:

- No Auto-Submitted: the read receipt (RFC 8098) is noise by its report-type.
- A disposition notification is not a delivery report, so the delivery-report exemption does not apply.

Files, in order:

1. `01_read_receipt.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_read_receipt.eml`: noise (`Content-Type: multipart/report; report-type=disposition-notification`)

After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: RFC 8098 §9; MimeKit `disposition-notification.txt`. Licenses: MimeKit test data: MIT; RFC examples: IETF Trust.
