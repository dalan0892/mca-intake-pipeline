# Case 67. Filter: a real Outlook automatic reply is noise

Priya's Outlook automatic reply as Exchange writes it: subject `Automatic reply:`, `X-Auto-Response-Suppress: All`, `X-MS-Exchange-Inbox-Rules-Loop`, an empty `X-MS-TNEF-Correlator`; no `Auto-Submitted`, no `X-Autoreply`.

Before: an empty database.

Expected: run 1, `01_outlook_automatic_reply.eml`: noise (`X-Auto-Response-Suppress: All`). After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- Outlook / Exchange marks its automatic reply only by `X-Auto-Response-Suppress: All` and the subject `Automatic reply:`; no Auto-Submitted, no X-Autoreply.
- Exchange also sets X-Auto-Response-Suppress on ordinary emails; here the subject says it is an automatic reply.

Template: Sisimai `rfc3834-02.eml`.
