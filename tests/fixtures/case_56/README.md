# Case 56. Filter: an auto-reply marked only by Precedence: auto_reply is noise

An auto-reply marked only by `Precedence: auto_reply`, under an ordinary `Re:` subject.

Before: an empty database.

Expected: run 1, `01_precedence_auto_reply.eml`: noise (`Precedence: auto_reply`). After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- No Auto-Submitted and no X-Autoreply; the subject is an ordinary `Re:`.

Our own, after RFC 3834 §3.1.8.
