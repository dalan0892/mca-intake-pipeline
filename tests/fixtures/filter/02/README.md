# filter/02: a reply in case A's thread with a PDF goes to the agent with candidate A

Mike Castillo replies in case A's thread (`Re:` + case A's subject, `In-Reply-To` and `References` = case A's submission) with a voided-check PDF.

What it checks in the filter:

- References names case A's submission: A is a candidate, never a verdict; the email stays out of the case.
- The PDF is stored as an attachment of the email, not as a document of case A.

Files, in order:

1. `01_reply_in_case_thread.eml`

Before: case A from case 1 (`awaiting_client`) and our request for the November statement in `outbox`.

Expected, per file and run:

- run 1, `01_reply_in_case_thread.eml`: agent, candidates A

After: inbound rows: 1, attachment rows: 1, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: RFC 5322 appendix A.2 (reply); Gmail skeleton after Sisimai `lhost-googleworkspace-01.eml`. Licenses: Sisimai set-of-emails: BSD 2-Clause; RFC examples: IETF Trust.
