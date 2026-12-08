# filter/25: an auto-reply stored before a crash gets exactly one noise decision

A vacation reply was stored through `POST /inbound` and the run stopped before its noise decision (`given.stored`). The run reads the same file again.

What it checks in the filter:

- The email is already stored, without a decision, with the same headers: the rerun after a crash checks it for noise like a new one.
- No second inbound row and no second inbound_received; exactly one noise_received.

Files, in order:

1. `01_vacation_reply.eml`

Before: `01_vacation_reply.eml` stored without a decision.

Expected, per file and run:

- run 1, `01_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`)

After: inbound rows: 0, attachment rows: 0, events: noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: our own; shaped like filter/14 (Sisimai `rfc3834-01.eml`, RFC 3834 §7). Licenses: Sisimai set-of-emails: BSD 2-Clause; RFC examples: IETF Trust.
