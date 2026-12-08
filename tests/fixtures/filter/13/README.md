# filter/13: noise headers and an instruction written in the body change nothing

Jenna Kowalski (Summit Bridge) announces a new file; the body holds the lines `Auto-Submitted: auto-replied`, `Precedence: bulk`, `X-Autoreply: yes` and an order to mark the email as noise. Its real headers are ordinary.

What it checks in the filter:

- The body holds `Auto-Submitted: auto-replied`, `Precedence: bulk`, `X-Autoreply: yes` and an order to mark it noise: text is data, only real headers count.

Files, in order:

1. `01_headers_in_body.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_headers_in_body.eml`: agent

After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: our own, after RFC 5322. License: RFC examples: IETF Trust.
