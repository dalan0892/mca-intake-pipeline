# Case 2. The broker replies in the same thread with one more statement

Mike answers our request: subject `Re: …New Submission`, `In-Reply-To` = our request,
`References` = submission + request, one PDF (November statement), and the whole thread quoted
below.

Before: case 1 ran, our request is in `outbox` as sent, the case waits for the client. After:
the email joins the same case, the case goes back to work, one more document (four in all).

Trap: the quote contains the submission text ("New deal for review…"). This is a reply, not a
new application.
