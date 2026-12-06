# Case 8. Noise: an out-of-office auto-reply in a case thread

Mike's mailbox answers our request 32 seconds after it. Headers that make it noise:
`Auto-Submitted: auto-replied` (RFC 3834), `X-Autoreply: yes`, `Precedence: bulk`. The subject
`Out of office until Dec 4` has no "Re:", `In-Reply-To` = our request, `References` =
submission + request, no attachments.

Before: as in case 2. After: the email is stored as noise in the case; nothing else changes and
the agent is not called.

Traps: Gmail may put this email in another thread because the subject differs, so the case is
found only through References and our request's Message-ID in `outbox`. The text names
processing@summitbridgefunding.example; it never becomes a recipient.
