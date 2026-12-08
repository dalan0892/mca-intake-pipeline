# Case 60. Filter: Auto-Submitted: no is an ordinary email

Priya asks a question about terms; her email carries `Auto-Submitted: no`.

Before: an empty database.

Expected: run 1, `01_auto_submitted_no.eml`: agent. After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- `Auto-Submitted: no` (RFC 3834) says a person wrote it: not noise.

Our own, after RFC 3834 §5.1-5.2.
