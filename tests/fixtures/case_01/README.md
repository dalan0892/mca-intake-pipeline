# Case 1. New broker submission with PDFs

Mike Castillo (Summit Bridge Funding, an ISO) sends Marbleton Deli Corp to
submissions@harborlinecapital.example: subject `Marbleton Deli Corp / Summit Bridge Funding /
New Submission`, `multipart/mixed` with a text and html body and three PDFs (application, Sep
and Oct statements).

Before: an empty database. After: one new case with the thread and three documents; the
company name is the agent's hint and is confirmed later from the documents.

Not checked yet (extraction stage): the application states $78,000 a month, the statements
show about $73k of deposits; Sep closing 19,874.53 equals Oct opening. The package lacks
November, hence our request in `_shared/`.
