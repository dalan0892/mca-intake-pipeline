# filter/20: Auto-Submitted: no is an ordinary email

Priya asks a question about terms; her email carries `Auto-Submitted: no`.

What it checks in the filter:

- `Auto-Submitted: no` (RFC 3834) says a person wrote it: not noise.

Files, in order:

1. `01_auto_submitted_no.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_auto_submitted_no.eml`: agent

After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: our own, after RFC 3834 §5.1-5.2. License: RFC examples: IETF Trust.
