# Case 46. Filter: another company's PDF in case A's thread goes to the agent with candidate A

Mike sends another company (Astoria Florist Inc) and its application PDF into case A's thread (`References` = case A's submission).

Before: case A from case 1 (`awaiting_client`) and our request for the November statement in `outbox`.

Expected: run 1, `01_other_company_in_thread.eml`: agent, candidates A. After: inbound rows: 1, attachment rows: 1, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The thread is case A's, the company is not: the filter only names A as a candidate and decides nothing.

Template: as case 42.
