# Case 10. The broker sends a new company into an old case thread

Mike replies in the Marbleton Deli thread (subject `Re: Marbleton Deli Corp / Summit Bridge
Funding / New Submission`, `In-Reply-To` = our request, `References` = submission + request), but
the email is about another business: "Also another deal for you… Queens Auto Repair LLC", with
its application and November statement. The thread is quoted below.

Before: as in case 2 (case 1 ran, our request is in `outbox`, the case waits for the client).
After: the thread points at the Marbleton case, the agent sees another company and raises a
hard `company_mismatch` flag on that case and on the email. The email joins no case, no
documents are stored, the Marbleton case keeps its status.

Trap: everything in the headers says "Marbleton"; only the text and the PDFs say otherwise.
