# filter/09: a delivery report without report-type is not noise

A list relay returns an email of ours: `multipart/report` without `report-type`, with `message/DELIVERY-STATUS` and `MESSAGE/RFC822` parts (case as written), plus `Precedence: bulk` and `List-Id`.

What it checks in the filter:

- `Precedence: bulk` and List-Id with no candidate case would make it mailing noise.
- The report has no report-type parameter, but a message/DELIVERY-STATUS part (types compared ignoring case) makes it a delivery report.
- The returned MESSAGE/RFC822 part has no Content-Disposition: it is not an attachment.

Files, in order:

1. `01_bounce_no_report_type.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_bounce_no_report_type.eml`: agent

After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: CPython `msg_16.txt`. License: CPython test data: PSF License 2.0.
