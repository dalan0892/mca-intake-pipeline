# Case 65. Filter: a second run over the same folder creates nothing

The folder (a submission, a vacation reply, a file without headers) goes through the filter twice.

Before: an empty database.

Expected: run 1, `01_submission.eml`: agent; run 1, `02_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`); run 1, `03_no_headers.eml`: rejected (`malformed_email`); run 2, `01_submission.eml`: agent; run 2, `02_vacation_reply.eml`: duplicate; run 2, `03_no_headers.eml`: rejected (`malformed_email`). After: inbound rows: 2, attachment rows: 1, events: inbound_received, inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- Run 2: the submission is stored without a decision and unchanged, so it is checked again and goes to the agent; nothing is written.
- Run 2: the vacation reply already has its noise decision: a duplicate.
- Run 2: the file without headers is rejected again; a rejected file is tried on every run.

Our own; shaped like cases 62 and 54.
