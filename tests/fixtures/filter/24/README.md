# filter/24: a second run over the same folder creates nothing

The folder (a submission, a vacation reply, a file without headers) goes through the filter twice.

What it checks in the filter:

- Run 2: the submission is stored without a decision and unchanged, so it is checked again and goes to the agent; nothing is written.
- Run 2: the vacation reply already has its noise decision: a duplicate.
- Run 2: the file without headers is rejected again; a rejected file is tried on every run.

Files, in order (the folder runs twice):

1. `01_submission.eml`
2. `02_vacation_reply.eml`
3. `03_no_headers.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_submission.eml`: agent
- run 1, `02_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`)
- run 1, `03_no_headers.eml`: rejected (`malformed_email`)
- run 2, `01_submission.eml`: agent
- run 2, `02_vacation_reply.eml`: duplicate
- run 2, `03_no_headers.eml`: rejected (`malformed_email`)

After: inbound rows: 2, attachment rows: 1, events: inbound_received, inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: our own; shaped like filter/22 and filter/14 (MimeKit `simple-multipart.eml`, CPython `msg_15.txt`, Sisimai `rfc3834-01.eml`, RFC 3834). Licenses: CPython test data: PSF License 2.0; Sisimai set-of-emails: BSD 2-Clause; MimeKit test data: MIT; RFC examples: IETF Trust.
