# Case 61. Filter: a subject that says out of office is not noise

Jenna writes that she is out of office until Monday; the subject says so, the headers are those of a person's email.

Before: an empty database.

Expected: run 1, `01_out_of_office_subject.eml`: agent. After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The subject `Out of office until Monday` is a person's words; no auto-reply header, so not noise.

Our own, after RFC 5322.
