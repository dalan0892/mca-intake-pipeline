# filter/19: an auto-reply with a signature logo is noise

Priya's vacation reply (`Auto-Submitted: auto-replied`) shows her signature logo: `multipart/related` with the html and `image/png` `inline; filename=image001.png`, referenced by `cid:`.

What it checks in the filter:

- The PNG is an inline image of the html (Content-ID, `cid:`), not an attachment: no inbound_attachments row, and it does not stop the email being noise.

Files, in order:

1. `01_auto_reply_with_logo.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_auto_reply_with_logo.eml`: noise (`Auto-Submitted: auto-replied`)

After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: RFC 2392 (`cid:`), RFC 2387; related skeleton after Sisimai `lhost-googleworkspace-01.eml`. Licenses: Sisimai set-of-emails: BSD 2-Clause; RFC examples: IETF Trust.
