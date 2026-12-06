# Exam fixtures

Intake cases from `fic/intake-cases.md` as real emails plus the expected outcome of each.
Everything is fictional: broker, company, bank, people and `.example` domains; every PDF is
marked SAMPLE / SYNTHETIC and lives only inside its `.eml`.

```
_generator/gen.py   builds the emails of cases 1, 2, 8, 10, 18 and 22 (deterministic)
_shared/            our outgoing emails that seed `outbox` (never fed to intake)
case_NN/            the input emails, expected.json, README.md (story and traps)
```

The format of `expected.json` is `tests/exam/expected.py`; its module docstring lists the
rules. `tests/test_exam_fixtures.py` checks that every file is valid and agrees with its
emails (Message-IDs, References, attachment sha256, `given.after` order, case letters).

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

## Regenerating

CI never runs the generator: another reportlab version may change the PDF bytes and with them
the sha256 values in `expected.json`. To rebuild after changing the story:

```bash
pip install -e ".[fixtures]"
python -I tests/fixtures/_generator/gen.py
```

With the same reportlab the output is byte-identical. If the PDFs change, update the sha256
values in `expected.json`; the fixture tests point at any mismatch.

## Sources

The submission format follows public funder and ISO guidelines (subject "Merchant / Broker /
Submission", short deal summary, files `Merchant_App.pdf` and `Merchant_Statements.pdf`). The
headers follow RFC 5322 §3.6.4 (`Message-ID`, `In-Reply-To`, `References`) and RFC 3834
(`Auto-Submitted: auto-replied`); Gmail vacation replies add `Precedence: bulk` and
`X-Autoreply: yes` by observation. A Gmail thread needs both References and the same subject,
so an auto-reply with its own subject can land in another thread.
