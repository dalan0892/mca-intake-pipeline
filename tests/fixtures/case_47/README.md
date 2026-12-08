# Case 47. Filter: a second mailbox's copy of an undecided email goes to the agent and writes nothing

Case 41's email as a second mailbox (underwriting@) stores it: the same Message-ID, body and attachments; only `Delivered-To` and `Received` differ. Case 41 runs first, and with no agent its email stays stored without a decision.

Before: case 41 has run.

Expected: run 1, `01_submission_second_mailbox_copy.eml`: agent. After: inbound rows: 0, attachment rows: 0, events: none; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- Same Message-ID as case 41's email, other Delivered-To and Received: the API already has it, without a decision.
- The headers differ, so it is a copy: a copy never decides for the original; nothing new is stored.

Template: trace headers after RFC 5321 §4.4 and RFC 5322 §3.6.7; the base is case 41.
