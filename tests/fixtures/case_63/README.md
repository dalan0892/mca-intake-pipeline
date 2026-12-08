# Case 63. Filter: a subject over the limit is cut and the email goes to the agent

Priya's subject has 12 000 characters, folded over many lines; the contract allows 10 000.

Before: an empty database.

Expected: run 1, `01_long_subject.eml`: agent. After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The subject has 12 000 characters, folded over many lines; the source cuts it to the contract's 10 000, so the API accepts the email.

Our own, after RFC 5322 §2.1.1 and §2.2.3 (folding).
