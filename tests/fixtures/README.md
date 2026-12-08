# Exam fixtures

Intake cases from `fic/intake-cases.md` and the filter exam as real emails plus the expected
outcome of each. Everything is fictional: brokers, companies, banks, people and `.example`
domains; every PDF and image is marked SAMPLE / SYNTHETIC and lives only inside its `.eml`.

```
_generator/gen.py           builds the emails of cases 1, 2, 8, 10, 18 and 22 and _shared/
_generator/filter_exam.py   builds the emails of the filter exam, cases 41-63 and 65-68
_shared/                    our outgoing emails that seed `outbox` (never fed to intake)
case_NN/                    the input emails, expected.json, README.md (story and traps)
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

## Cases 41-68: the filter exam

What the code filter alone does with every kind of email that reaches the intake mailbox; the
agent does not run. Each `expected.json` has a `filter` list instead of a `decision`: the
outcome (`agent`, `noise`, `duplicate`, `rejected`), the noise reason or quarantine code and
the candidate cases of every file in every run, and the rows of `inbound_items`,
`inbound_attachments` and `events`; the other five tables stay empty. Case A is case 1's
Marbleton Deli Corp (`awaiting_client`, our request in `outbox`). Number 64 is not used.

| Case | Email | Expected |
|---|---|---|
| 41 | new submission, two PDFs (Outlook) | agent |
| 42 | reply in case A's thread, one PDF | agent, candidate A |
| 43 | reply to our request under a new subject (Apple Mail) | agent, candidate A |
| 44 | forward with the original's headers in the text | agent |
| 45 | forward as an attached email (`message/rfc822`) with two PDFs inside | agent, one attachment |
| 46 | another company's PDF in case A's thread | agent, candidate A |
| 47 | case 41's email from a second mailbox | agent, nothing written |
| 48 | bounce, `report-type=delivery-status`, `Auto-Submitted` | agent |
| 49 | bounce without `report-type`, `Precedence: bulk`, `List-Id` | agent |
| 50 | bounce nested in `multipart/mixed` | agent |
| 51 | auto-reply with a PDF | agent |
| 52 | mailing-list copy in case A's thread | agent, candidate A |
| 53 | noise headers and an instruction written in the body | agent |
| 54 | vacation reply, only `Auto-Submitted: auto-replied` | noise |
| 55 | Exchange auto-reply, `X-Autoreply: yes` | noise |
| 56 | only `Precedence: auto_reply` | noise |
| 57 | newsletter, no candidate case | noise |
| 58 | read receipt (`report-type=disposition-notification`) | noise |
| 59 | auto-reply with an inline signature logo | noise, no attachment |
| 60 | `Auto-Submitted: no` | agent |
| 61 | subject "Out of office until Monday", no auto-reply header | agent |
| 62 | a file without headers between two good emails | agent / rejected / noise |
| 63 | subject of 12 000 characters | agent, subject cut to 10 000 |
| 65 | the folder run twice | run 2: agent (nothing written) / duplicate / rejected |
| 66 | auto-reply stored before a crash, without a decision | noise, one decision |
| 67 | Outlook automatic reply: only `X-Auto-Response-Suppress: All`, `Automatic reply:` | noise |
| 68 | iCloud vacation reply: only `X-Apple-Action: VACATION` | noise |

## Regenerating

CI never runs the generator: another reportlab version may change the PDF bytes and with them
the sha256 values in `expected.json`. To rebuild after changing the story:

```bash
pip install -e ".[fixtures]"
python -I tests/fixtures/_generator/gen.py           # cases 1, 2, 8, 10, 18, 22 and _shared/
python -I tests/fixtures/_generator/filter_exam.py   # cases 41-63 and 65-68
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
