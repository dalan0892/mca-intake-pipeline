# Case 66. Filter: an auto-reply stored before a crash gets exactly one noise decision

A vacation reply was stored through `POST /inbound` and the run stopped before its noise decision (`given.stored`). The run reads the same file again.

Before: `01_vacation_reply.eml` stored without a decision.

Expected: run 1, `01_vacation_reply.eml`: noise (`Auto-Submitted: auto-replied`). After: inbound rows: 0, attachment rows: 0, events: noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The email is already stored, without a decision, with the same headers: the rerun after a crash checks it for noise like a new one.
- No second inbound row and no second inbound_received; exactly one noise_received.

Our own; shaped like case 54.
