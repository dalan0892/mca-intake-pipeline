# Case 43. Filter: a reply to our request under a new subject goes to the agent with candidate A

Mike answers our request for the November statement from Apple Mail under a new subject; `In-Reply-To` = `References` = our request's Message-ID, which is in `outbox`.

Before: case A from case 1 (`awaiting_client`) and our request for the November statement in `outbox`.

Expected: run 1, `01_reply_to_our_request.eml`: agent, candidates A. After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The subject is new and References holds only our request: case A is found through outbox.message_id_header.
- Apple Mail writes `Message-Id` and `Mime-Version` in mixed case.

Template: RFC 5322 appendix A.2; Apple Mail headers after the original quoted in Sisimai `lhost-gmail-01.eml`.
