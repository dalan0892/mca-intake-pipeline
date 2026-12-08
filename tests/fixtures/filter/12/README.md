# filter/12: a mailing-list copy in case A's thread goes to the agent with candidate A

Mike's message in case A's thread arrives through a mailing list: `List-Id`, `List-Unsubscribe`, `List-Post`, `List-Help`, `Precedence: list`; `References` = case A's submission.

What it checks in the filter:

- List-Id, List-Unsubscribe and `Precedence: list` make a mailing noise only when no case is a candidate; References names case A.

Files, in order:

1. `01_list_copy_in_case_thread.eml`

Before: case A from case 1 (`awaiting_client`) and our request for the November statement in `outbox`.

Expected, per file and run:

- run 1, `01_list_copy_in_case_thread.eml`: agent, candidates A

After: inbound rows: 1, attachment rows: 0, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: CPython `msg_16.txt` / `msg_25.txt` (List-* headers); RFC 2369, RFC 2919. Licenses: CPython test data: PSF License 2.0; RFC examples: IETF Trust.
