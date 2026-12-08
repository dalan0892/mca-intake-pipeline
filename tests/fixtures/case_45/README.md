# Case 45. Filter: a forward as an attached email goes to the agent; the attached email is one attachment

Priya forwards the merchant's email (Canarsie Laundromat Corp) as an attachment: one `message/rfc822` part with `Content-Disposition: attachment`; the two PDFs are inside it.

Before: an empty database.

Expected: run 1, `01_forwarded_as_attachment.eml`: agent. After: inbound rows: 1, attachment rows: 1, events: inbound_received; no case, thread, document, flag or outbox row (the agent does not run).

Traps:

- The two PDFs live inside the attached message/rfc822 part: they are not attachments of the email itself.
- The attachment's sha256 is over the attached email's bytes as they stand in the file (CRLF).

Template: CPython `msg_42.txt` (mixed, message/rfc822, mixed); RFC 2046 §5.2.1.
