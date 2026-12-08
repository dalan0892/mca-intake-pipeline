# filter/07: a second mailbox's copy of an undecided email goes to the agent and writes nothing

filter/01's email as a second mailbox (underwriting@) stores it: the same Message-ID, body and attachments; only `Delivered-To` and `Received` differ. filter/01 runs first, and with no agent its email stays stored without a decision.

What it checks in the filter:

- Same Message-ID as filter/01's email, other Delivered-To and Received: the API already has it, without a decision.
- The headers differ, so it is a copy: a copy never decides for the original; nothing new is stored.

Files, in order:

1. `01_submission_second_mailbox_copy.eml`

Before: filter/01 has run.

Expected, per file and run:

- run 1, `01_submission_second_mailbox_copy.eml`: agent

After: inbound rows: 0, attachment rows: 0, events: none; no case, thread, document, flag or outbox row (the agent does not run).

Template: trace headers after RFC 5321 §4.4 and RFC 5322 §3.6.7; the rest is filter/01's email (MimeKit `simple-multipart.eml`, CPython `msg_15.txt`, Sisimai `lhost-office365-08.eml`). Licenses: CPython test data: PSF License 2.0; Sisimai set-of-emails: BSD 2-Clause; MimeKit test data: MIT; RFC examples: IETF Trust.
