# Case 18. One email in two mailboxes

Mike's submission from case 1 was also sent to `underwriting@harborlinecapital.example` as a
blind copy, so the second mailbox stores its own copy. The copy has the same `Message-ID`, body
and attachments; only the delivery headers (`Delivered-To`, `Received`) differ. In Gmail it would
also have another message id.

Before: case 1 ran, so the original is stored and case A exists. After: the copy is a duplicate
by `Message-ID`. Nothing is written anywhere.

Trap: a source that dedups only by its own id (Gmail id, file name) would open a second case.
