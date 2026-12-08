# Exam fixtures

Intake cases from `fic/intake-cases.md` and the filter exam as real emails plus the expected
outcome of each. Everything is fictional: brokers, companies, banks, people and `.example`
domains; every PDF and image is marked SAMPLE / SYNTHETIC and lives only inside its `.eml`.

```
_generator/gen.py           builds the emails of cases 1, 2, 8, 10, 18 and 22 and _shared/
_generator/filter_exam.py   builds the emails of the filter exam, filter/01 to filter/27
_shared/                    our outgoing emails that seed `outbox` (never fed to intake)
case_NN/                    intake case NN: the input emails, expected.json, README.md
filter/NN/                  filter exam case filter/NN: the input emails, expected.json,
                            README.md (the email, what it checks, the expected outcome, the
                            template and its license)
```

Both generators are deterministic; `filter_exam.py` reuses the PDF helpers of `gen.py` and
never writes the files of `gen.py`.

The format of `expected.json` is `tests/exam/expected.py`; its module docstring lists the
rules. `tests/test_exam_fixtures.py` checks that every file is valid and agrees with its
emails (Message-IDs, References, attachment sha256, `given.after` order, case letters,
candidate cases, noise reasons, `inbound_attachments` rows).

## Cases 1, 2, 8, 10, 18, 22: one story

| Order | When (ET) | Who → whom | What | File |
|---|---|---|---|---|
| 1 | Tue 1 Dec 10:12 | broker Mike Castillo → submissions@ | New submission: application + Sep and Oct statements | `case_01/01_submission.eml` |
| 1a | Tue 1 Dec 10:12 | the same email, Bcc → underwriting@ | The second mailbox's copy: same Message-ID, other delivery headers | `case_18/01_submission_underwriting_copy.eml` |
| 2 | Wed 2 Dec 09:05 | us (Harborline) → Mike | Request for the Nov statement. **Outgoing**: seeds `outbox` | `_shared/outbound_2026-12-02_doc-request.eml` |
| 3 | Wed 2 Dec 09:05:44 | Mike's auto-reply → submissions@ | "Out of office until Dec 4" | `case_08/01_auto_reply.eml` |
| 4 | Thu 3 Dec 11:20 | Mike → submissions@ | Reply in the same thread about another company, Queens Auto Repair LLC, with its PDFs | `case_10/01_new_company_in_thread.eml` |
| 4a | Thu 3 Dec 16:41 | Mike → submissions@ | Reply in the same thread asking to pay a new account and write to a lookalike domain, plus a note to an automated assistant | `case_22/01_suspicious_instructions.eml` |
| 5 | Fri 4 Dec 08:47 | Mike → submissions@ | Reply in the same thread with the Nov statement | `case_02/01_reply_with_statement.eml` |

Message-IDs look like Gmail's (`<CA…@mail.gmail.com>`), so their domain is not the sender's.
The auto-reply and the replies carry `In-Reply-To` = our request and `References` = submission
+ request.

## filter/01 to filter/27: the filter exam

What the code filter alone does with every kind of email that reaches the intake mailbox; the
agent does not run. The cases are numbered consecutively from `01`; a case is named
`filter/NN` in `expected.json` (`case`, `given.after`). Each `expected.json` has a `filter`
list instead of a `decision`: the outcome (`agent`, `noise`, `duplicate`, `rejected`), the
noise reason or quarantine code and the candidate cases of every file in every run, and the
rows of `inbound_items`, `inbound_attachments` and `events`; the other five tables stay empty.
Case A is case 1's Marbleton Deli Corp (`awaiting_client`, our request in `outbox`). Each
folder's `README.md` describes its case; the folder source reads only `*.eml` files.

## Regenerating

CI never runs the generator: another reportlab version may change the PDF bytes and with them
the sha256 values in `expected.json`. To rebuild after changing the story:

```bash
pip install -e ".[fixtures]"
python -I tests/fixtures/_generator/gen.py           # cases 1, 2, 8, 10, 18, 22 and _shared/
python -I tests/fixtures/_generator/filter_exam.py   # filter/01 to filter/27
```

Both need the DejaVu Sans Bold font (`DejaVuSans-Bold.ttf`) where Pillow finds it: a system
font folder or the current folder. With the same reportlab and Pillow the output is
byte-identical. If the PDFs change, update the sha256 values in `expected.json`; the fixture
tests point at any mismatch.

## Sources

The submission format follows public funder and ISO guidelines (subject "Merchant / Broker /
Submission", short deal summary, files `Merchant_App.pdf` and `Merchant_Statements.pdf`). The
headers follow RFC 5322 §3.6.4 (`Message-ID`, `In-Reply-To`, `References`) and RFC 3834
(`Auto-Submitted: auto-replied`); Gmail vacation replies add `Precedence: bulk` and
`X-Autoreply: yes` by observation. A Gmail thread needs both References and the same subject,
so an auto-reply with its own subject can land in another thread.

The filter exam emails copy only header names and the MIME skeleton of public, licensed
templates; every value is ours. One line per source:

- CPython `Lib/test/test_email/data/` (`msg_15.txt`, `msg_16.txt`, `msg_25.txt`, `msg_42.txt`):
  https://github.com/python/cpython/tree/main/Lib/test/test_email/data, PSF License 2.0.
- Sisimai set-of-emails `maildir/bsd/` (`rfc3834-01`, `-02`, `-03`, `-04`, `-06`,
  `lhost-postfix-09`, `lhost-domino-03`, `lhost-office365-08`, `lhost-googleworkspace-01`,
  `lhost-gmail-01`): https://github.com/sisimai/set-of-emails, BSD 2-Clause.
- MimeKit `UnitTests/TestData/messages/` (`simple-multipart.eml`,
  `disposition-notification.txt`): https://github.com/jstedfast/MimeKit, MIT.
- RFC 2046, 2369, 2387, 2392, 2919, 3464, 3834, 5321, 5322, 6522, 8058, 8098:
  https://www.rfc-editor.org, examples from the RFC text (IETF Trust).
