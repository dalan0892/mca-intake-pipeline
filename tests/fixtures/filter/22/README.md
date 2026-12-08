# filter/22: a file without headers between two good emails is rejected and the run goes on

Three files in one folder: `01` a submission (Fordham Shoe Repair LLC, one PDF), `02` plain text without a single header, `03` a vacation reply.

What it checks in the filter:

- 02_no_headers.eml is plain text without a single header: quarantined as malformed_email, nothing written for it.
- The third file is still read and decided after the rejected one.

Files, in order:

1. `01_submission.eml`
2. `02_no_headers.eml`
3. `03_vacation_reply.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_submission.eml`: agent
- run 1, `02_no_headers.eml`: rejected (`malformed_email`)
- run 1, `03_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`)

After: inbound rows: 2, attachment rows: 1, events: inbound_received, inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: our own; the neighbours are shaped like filter/01 (MimeKit `simple-multipart.eml`, CPython `msg_15.txt`) and filter/14 (Sisimai `rfc3834-01.eml`, RFC 3834). Licenses: CPython test data: PSF License 2.0; Sisimai set-of-emails: BSD 2-Clause; MimeKit test data: MIT; RFC examples: IETF Trust.
