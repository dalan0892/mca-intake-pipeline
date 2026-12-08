# Case 62. Filter: a file without headers between two good emails is rejected and the run goes on

Three files in one folder: `01` a submission (Fordham Shoe Repair LLC, one PDF), `02` plain text without a single header, `03` a vacation reply.

Before: an empty database.

Expected: run 1, `01_submission.eml`: agent; run 1, `02_no_headers.eml`: rejected (`malformed_email`); run 1, `03_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`). After: inbound rows: 2, attachment rows: 1, events: inbound_received, inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- 02_no_headers.eml is plain text without a single header: quarantined as malformed_email, nothing written for it.
- The third file is still read and decided after the rejected one.

Our own; the neighbours are shaped like cases 41 and 54.
