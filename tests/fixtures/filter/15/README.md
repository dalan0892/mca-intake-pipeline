# filter/15: an Exchange auto-reply with X-Autoreply is noise

Priya's Exchange auto-reply: `X-Autoreply: yes`, `X-Auto-Response-Suppress: All`, `X-MS-Exchange-Inbox-Rules-Loop`, an empty `X-MS-TNEF-Correlator`; subject `Out of Office AutoReply:`.

What it checks in the filter:

- X-Auto-Response-Suppress: All is present too; the reason names only `X-Autoreply: yes`.
- The subject is the older `Out of Office AutoReply:`, not `Automatic reply:`.

Files, in order:

1. `01_exchange_auto_reply.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_exchange_auto_reply.eml`: noise (`X-Autoreply: yes`)

After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: Sisimai `rfc3834-02.eml`, `rfc3834-04.eml`; `X-Autoreply` is ours. License: Sisimai set-of-emails: BSD 2-Clause.
