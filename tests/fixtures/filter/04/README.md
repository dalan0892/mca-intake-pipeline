# filter/04: a forward with the original headers in its text goes to the agent

Mike forwards a merchant's email (Riverdale Hardware LLC) inline: the original's From, Date, Subject and To are lines of the text under `---------- Forwarded message ---------`. One PDF, no `References`.

What it checks in the filter:

- The From, Date, Subject and To lines of the forwarded email are text in the body, not headers.
- No References: no candidate case.

Files, in order:

1. `01_forwarded_inline.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_forwarded_inline.eml`: agent

After: inbound rows: 1, attachment rows: 1, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: our own, after RFC 5322 §3.6.4 (a forward carries no References). License: RFC examples: IETF Trust.
