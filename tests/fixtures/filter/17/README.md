# filter/17: a newsletter with no candidate case is noise

A newsletter (LenderWire Weekly): `List-Id`, `List-Unsubscribe`, `List-Unsubscribe-Post`, `Precedence: bulk`, text and html; no case is a candidate.

What it checks in the filter:

- The reason names all three headers, in the order of the email, joined by `; `.
- List-Unsubscribe-Post is present too and is not part of the reason.

Files, in order:

1. `01_newsletter.eml`

Before: an empty database.

Expected, per file and run:

- run 1, `01_newsletter.eml`: noise (`List-Id: LenderWire Weekly <weekly.lenderwire.example>; List-Unsubscribe: <https://lenderwire.example/unsubscribe/7f3a9c>; Precedence: bulk`)

After: inbound rows: 1, attachment rows: 0, events: inbound_received, noise_received; no case, thread, document, flag or outbox row (the agent does not run).

Template: CPython `msg_16.txt` (List-*); RFC 2369, RFC 2919, RFC 8058. Licenses: CPython test data: PSF License 2.0; RFC examples: IETF Trust.
