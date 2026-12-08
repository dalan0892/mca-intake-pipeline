"""Acceptance tests: new noise signals (Outlook, iCloud auto-replies and read receipts).

Each test names the rule of the step's contract it checks (r1-r6) in its name.

r1: `X-Auto-Response-Suppress` (any value) together with a subject that starts with
`Automatic reply:` (case ignored, after leading spaces) is an auto-reply; reason
`X-Auto-Response-Suppress: <value>`.
r2: `X-Auto-Response-Suppress` without such a subject is not a signal.
r3: `X-Apple-Action: VACATION` (case ignored) is an auto-reply, reason `X-Apple-Action: VACATION`;
other values of `X-Apple-Action` are not a signal.
r4: `Content-Type: multipart/report; report-type=disposition-notification` (a read receipt) is
noise even with a candidate case; the reason is exactly that, without `boundary` or other
parameters.
r5: unchanged: attachments and delivery reports are never noise, a copy never decides for the
original, reasons in header order, the reason length limit.
r6: the exam emails `filter/18`, `26`, `27` give their expected outcome and reason; the other
exam emails keep the outcome their `expected.json` says.

Most tests call the pure `noise_reason` on `InboundItem`s built here or read from the exam
fixtures by `FolderSource`; the copy rule runs `run_filter` against a fake API behind
`httpx.MockTransport`; the `db` test runs the three exam emails through `run_filter` against the
real API on PostgreSQL with the filter's key.
"""

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from exam.expected import Expected, load_expected
from factories import API_KEYS, FIXTURES, ListSource
from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.adapters.folder import FolderSource
from mca_intake.adapters.intake_api import IntakeApiClient
from mca_intake.core.filter import REASON_LIMIT, FilterResult, noise_reason, run_filter
from mca_intake.db.models import Event, InboundItemRecord
from mca_intake.domain import Role

T0 = datetime(2026, 12, 8, 18, 5, tzinfo=UTC)
CASE_THREAD = "<HL.20261204.0193.7c2e5a@harborlinecapital.example>"
SUPPRESS = "X-Auto-Response-Suppress"
APPLE = "X-Apple-Action"
MDN_REASON = "Content-Type: multipart/report; report-type=disposition-notification"
MDN_PARTS = ("multipart/report", "text/plain", "message/disposition-notification", "text/plain")
DSN_PARTS = ("multipart/report", "text/plain", "message/delivery-status", "text/rfc822-headers")
PDF = Attachment("statement.pdf", "application/pdf", b"%PDF-1.7 SAMPLE statement")
OUTLOOK_SUBJECT = "Automatic reply: Pelham Bay Bakery Inc - document request"


def email(
    *headers: tuple[str, str],
    attachments: tuple[Attachment, ...] = (),
    part_types: tuple[str, ...] = ("text/plain",),
) -> InboundItem:
    """An email with ordinary top headers, then `headers`; its subject is its `Subject` header."""
    own_id = f"<{uuid.uuid4()}@outlook.example>"
    top = (
        ("From", "Priya Raman <priya@northlakecapital.example>"),
        ("To", "submissions@harborlinecapital.example"),
        ("Date", "Tue, 08 Dec 2026 13:05:26 -0500"),
        ("Message-ID", own_id),
    )
    subject = next((value for name, value in headers if name.lower() == "subject"), "")
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="priya@northlakecapital.example",
        received_at=T0,
        body="I am away from the office until Monday.",
        thread_key=own_id,
        message_id=own_id,
        subject=subject,
        headers=(*top, *headers),
        attachments=attachments,
        part_types=part_types,
    )


def outlook_reply(value: str = "All", subject: str = OUTLOOK_SUBJECT) -> InboundItem:
    return email(("Subject", subject), (SUPPRESS, value))


# --- r1: Outlook automatic reply ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["All", "OOF, AutoReply", "DR, RN, NRN, OOF, AutoReply", "-1", "oof"]
)
@pytest.mark.parametrize("has_candidate", [False, True])
def test_r1_suppress_with_automatic_reply_subject_is_noise_with_the_header_as_reason(
    value: str, *, has_candidate: bool
) -> None:
    item = outlook_reply(value)

    assert noise_reason(item, has_candidate=has_candidate) == f"{SUPPRESS}: {value}"


@pytest.mark.parametrize(
    "subject",
    [
        "Automatic reply: Marbleton Deli Corp",
        "AUTOMATIC REPLY: Marbleton Deli Corp",
        "automatic reply: Marbleton Deli Corp",
        "Automatic Reply:Marbleton Deli Corp",
        "   Automatic reply: Marbleton Deli Corp",
        " automatic REPLY: x",
        "Automatic reply:",
    ],
)
def test_r1_subject_prefix_ignores_case_and_leading_spaces(subject: str) -> None:
    item = outlook_reply("All", subject)

    assert noise_reason(item, has_candidate=False) == f"{SUPPRESS}: All"


def test_r1_subject_before_the_suppress_header_counts_too() -> None:
    item = email((SUPPRESS, "OOF"), ("Subject", OUTLOOK_SUBJECT))

    assert noise_reason(item, has_candidate=True) == f"{SUPPRESS}: OOF"


def test_r1_outlook_reply_in_the_case_thread_is_noise_through_the_filter() -> None:
    item = replace(outlook_reply("All"), references=(CASE_THREAD,), in_reply_to=CASE_THREAD)
    fake = FakeApi()
    fake.candidates = [uuid.uuid4()]

    result = fake.run(item)

    assert (result.outcome, result.reason) == ("noise", f"{SUPPRESS}: All")
    assert [d["reason"] for d in fake.decisions()] == [f"{SUPPRESS}: All"]
    assert [d["case_id"] for d in fake.decisions()] == [str(fake.candidates[0])]


# --- r2: X-Auto-Response-Suppress alone is not a signal ---------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "Re: automatic reply needed",
        "Pelham Bay Bakery Inc - October statements",
        "RE: Automatic reply: Pelham Bay Bakery Inc",
        "Fwd: Automatic reply: Pelham Bay Bakery Inc",
        "Automatic replies are switched off",
        "Automatic reply - out of office",
        "Auto reply: Marbleton Deli Corp",
        "Out of office: Marbleton Deli Corp",
        "Your weekly funding digest",
        "",
    ],
)
@pytest.mark.parametrize("has_candidate", [False, True])
def test_r2_suppress_without_automatic_reply_subject_is_not_noise(
    subject: str, *, has_candidate: bool
) -> None:
    item = email(("Subject", subject), (SUPPRESS, "All"))

    assert noise_reason(item, has_candidate=has_candidate) is None


def test_r2_suppress_without_a_subject_header_is_not_noise() -> None:
    item = email((SUPPRESS, "OOF, AutoReply"))

    assert item.subject == ""
    assert noise_reason(item, has_candidate=False) is None


def test_r2_automatic_reply_subject_without_suppress_is_not_noise() -> None:
    item = email(("Subject", OUTLOOK_SUBJECT), ("X-MS-Exchange-Inbox-Rules-Loop", "a@b.example"))

    assert noise_reason(item, has_candidate=False) is None


def test_r2_suppress_on_an_ordinary_email_goes_to_the_agent_through_the_filter() -> None:
    item = email(("Subject", "Pelham Bay Bakery Inc - application"), (SUPPRESS, "All"))
    fake = FakeApi()

    result = fake.run(item)

    assert (result.outcome, result.reason) == ("agent", "")
    assert fake.decisions() == []


# --- r3: iCloud vacation reply -----------------------------------------------------------------


@pytest.mark.parametrize("has_candidate", [False, True])
def test_r3_apple_action_vacation_is_noise_with_its_reason(*, has_candidate: bool) -> None:
    item = email(("Subject", "Auto reply: Marbleton Deli Corp"), (APPLE, "VACATION"))

    assert noise_reason(item, has_candidate=has_candidate) == "X-Apple-Action: VACATION"


@pytest.mark.parametrize("value", ["vacation", "Vacation", "VaCaTiOn"])
def test_r3_apple_action_vacation_in_any_case_is_noise(value: str) -> None:
    item = email(("Subject", "Re: Marbleton Deli Corp"), (APPLE, value))

    reason = noise_reason(item, has_candidate=True)

    assert reason is not None
    assert reason.lower() == "x-apple-action: vacation"


@pytest.mark.parametrize("value", ["FORWARD", "REPLY", "NONE", "NOT-VACATION", "VACATIONS"])
@pytest.mark.parametrize("has_candidate", [False, True])
def test_r3_other_apple_action_values_are_not_noise(value: str, *, has_candidate: bool) -> None:
    item = email(("Subject", "Auto reply: Marbleton Deli Corp"), (APPLE, value))

    assert noise_reason(item, has_candidate=has_candidate) is None


def test_r3_apple_criteria_without_apple_action_is_not_noise() -> None:
    item = email(
        ("Subject", "Auto reply: Marbleton Deli Corp"),
        ("X-Apple-Criteria", "{kind=VACATION,startDate=2026-12-07T05:00:00Z}"),
    )

    assert noise_reason(item, has_candidate=False) is None


# --- r4: read receipt (MDN) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("Content-Type", "multipart/report; report-type=disposition-notification"),
        (
            "Content-Type",
            'multipart/report; report-type=disposition-notification; boundary="_000_SA1PR_"',
        ),
        (
            "Content-Type",
            'multipart/report; report-type="disposition-notification"; boundary="_000_SA1PR_"',
        ),
        ("Content-Type", "multipart/report;report-type=disposition-notification;boundary=b1"),
        (
            "Content-Type",
            'Multipart/Report;  Report-Type = Disposition-Notification; boundary="b1"',
        ),
        ("Content-Type", 'multipart/report; boundary="b1"; report-type=disposition-notification'),
        ("Content-Type", "MULTIPART/REPORT; REPORT-TYPE=DISPOSITION-NOTIFICATION"),
        ("Content-type", "multipart/report; report-type=disposition-notification; boundary=b2"),
        ("content-type", "multipart/report; report-type=disposition-notification"),
    ],
    ids=[
        "plain",
        "boundary",
        "quoted_type",
        "no_spaces",
        "mixed_case_spaces",
        "boundary_first",
        "upper_case",
        "icloud_name",
        "lower_name",
    ],
)
@pytest.mark.parametrize("has_candidate", [False, True])
def test_r4_read_receipt_is_noise_with_the_bare_content_type_as_reason(
    name: str, value: str, *, has_candidate: bool
) -> None:
    item = email(
        ("Subject", "Read: Pelham Bay Bakery Inc - document request"),
        ("MIME-Version", "1.0"),
        (name, value),
        part_types=MDN_PARTS,
    )

    assert noise_reason(item, has_candidate=has_candidate) == MDN_REASON


@pytest.mark.parametrize(
    "value",
    [
        "multipart/mixed; report-type=disposition-notification; boundary=b1",
        "multipart/report; boundary=b1",
        "text/plain; charset=us-ascii",
    ],
)
def test_r4_other_content_types_are_not_a_read_receipt(value: str) -> None:
    item = email(("Subject", "Read: Pelham Bay Bakery Inc"), ("Content-Type", value))

    assert noise_reason(item, has_candidate=False) is None


def test_r4_read_receipt_in_the_case_thread_is_noise_through_the_filter() -> None:
    item = email(
        ("Subject", "Read: Pelham Bay Bakery Inc - document request"),
        ("Content-Type", 'multipart/report; report-type=disposition-notification; boundary="b"'),
        part_types=MDN_PARTS,
    )
    item = replace(item, references=(CASE_THREAD,), in_reply_to=CASE_THREAD)
    fake = FakeApi()
    fake.candidates = [uuid.uuid4()]

    result = fake.run(item)

    assert (result.outcome, result.reason) == ("noise", MDN_REASON)
    assert [d["reason"] for d in fake.decisions()] == [MDN_REASON]


# --- r5: what does not change ------------------------------------------------------------------


SIGNALLED = {
    "outlook": lambda **kw: email(("Subject", OUTLOOK_SUBJECT), (SUPPRESS, "All"), **kw),
    "icloud": lambda **kw: email(("Subject", "Auto reply: x"), (APPLE, "VACATION"), **kw),
    "mdn": lambda **kw: email(
        ("Subject", "Read: x"),
        ("Content-Type", "multipart/report; report-type=disposition-notification; boundary=b"),
        **{"part_types": MDN_PARTS, **kw},
    ),
}


@pytest.mark.parametrize("kind", sorted(SIGNALLED))
@pytest.mark.parametrize("has_candidate", [False, True])
def test_r5_email_with_attachments_is_never_noise_for_each_new_signal(
    kind: str, *, has_candidate: bool
) -> None:
    item = SIGNALLED[kind](attachments=(PDF,))

    assert noise_reason(item, has_candidate=has_candidate) is None


@pytest.mark.parametrize(
    "extra",
    [
        ((SUPPRESS, "All"),),
        ((APPLE, "VACATION"),),
        ((SUPPRESS, "All"), (APPLE, "VACATION")),
    ],
    ids=["suppress", "apple", "both"],
)
@pytest.mark.parametrize(
    ("content_type", "part_types"),
    [
        ('multipart/report; report-type=delivery-status; boundary="b"', DSN_PARTS),
        ('multipart/mixed; boundary="b"', ("multipart/mixed", "text/plain", *DSN_PARTS[2:])),
    ],
    ids=["report_type", "delivery_status_part"],
)
def test_r5_delivery_report_with_new_signals_is_never_noise(
    extra: tuple[tuple[str, str], ...], content_type: str, part_types: tuple[str, ...]
) -> None:
    item = email(
        ("Subject", "Automatic reply: Undeliverable: Pelham Bay Bakery Inc"),
        *extra,
        ("Content-Type", content_type),
        part_types=part_types,
    )

    assert noise_reason(item, has_candidate=False) is None


def test_r5_read_receipt_header_with_a_delivery_status_part_is_not_noise() -> None:
    item = email(
        ("Subject", "Read: x"),
        ("Content-Type", "multipart/report; report-type=disposition-notification; boundary=b"),
        part_types=DSN_PARTS,
    )

    assert noise_reason(item, has_candidate=False) is None


def test_r5_reason_lists_every_signal_in_header_order() -> None:
    item = email(
        (APPLE, "VACATION"),
        ("Auto-Submitted", "auto-replied"),
        ("Subject", "Automatic reply: Marbleton Deli Corp"),
        (SUPPRESS, "All"),
        ("Content-Type", "multipart/report; report-type=disposition-notification; boundary=b"),
        ("X-Autoreply", "yes"),
        part_types=MDN_PARTS,
    )

    assert noise_reason(item, has_candidate=True) == (
        "X-Apple-Action: VACATION; Auto-Submitted: auto-replied; "
        f"{SUPPRESS}: All; {MDN_REASON}; X-Autoreply: yes"
    )


def test_r5_new_signal_after_a_mailing_header_keeps_header_order() -> None:
    item = email(
        ("List-Id", "LenderWire Weekly <weekly.lenderwire.example>"),
        ("Subject", "Automatic reply: LenderWire Weekly"),
        (SUPPRESS, "OOF"),
    )

    assert noise_reason(item, has_candidate=True) == (
        f"List-Id: LenderWire Weekly <weekly.lenderwire.example>; {SUPPRESS}: OOF"
    )


def test_r5_long_suppress_reason_is_cut_to_the_limit_with_an_ellipsis() -> None:
    value = "OOF, " * 600
    item = outlook_reply(value)

    reason = noise_reason(item, has_candidate=False)

    assert reason is not None
    assert len(reason) == REASON_LIMIT
    assert reason.endswith("…")
    assert reason[:-1] == f"{SUPPRESS}: {value}"[: REASON_LIMIT - 1]


def test_r5_reason_at_the_limit_is_not_cut() -> None:
    value = "x" * (REASON_LIMIT - len(f"{SUPPRESS}: "))
    item = outlook_reply(value)

    assert noise_reason(item, has_candidate=False) == f"{SUPPRESS}: {value}"


@pytest.mark.parametrize("kind", sorted(SIGNALLED))
def test_r5_copy_carrying_a_new_signal_never_decides_for_the_original(kind: str) -> None:
    signalled = SIGNALLED[kind]()
    original = replace(
        signalled,
        headers=tuple((n, v) for n, v in signalled.headers if n.lower() == "message-id"),
        subject="Pelham Bay Bakery Inc - application",
    )
    fake = FakeApi(kept=original)

    result = fake.run(signalled)

    assert (result.outcome, result.reason) == ("agent", "")
    assert fake.decisions() == []


@pytest.mark.parametrize("kind", sorted(SIGNALLED))
def test_r5_rerun_of_the_same_undecided_email_is_noise_by_a_new_signal(kind: str) -> None:
    item = SIGNALLED[kind]()
    fake = FakeApi(kept=item)

    result = fake.run(item)

    assert result.outcome == "noise"
    assert len(fake.decisions()) == 1


class FakeApi:
    """Answers the filter's calls; with `kept`, the email is already stored without a decision."""

    def __init__(self, kept: InboundItem | None = None) -> None:
        self.item_id = uuid.uuid4()
        self.kept = kept
        self.candidates: list[uuid.UUID] = []
        self.calls: list[tuple[str, str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "PUT" and path.startswith("/blobs/"):
            return httpx.Response(201)
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if request.method == "POST" and path == "/inbound":
            answer = {"id": str(self.item_id), "duplicate": self.kept is not None}
            return httpx.Response(201, json=answer)
        if path.endswith("/candidates"):
            found = [
                {"case_id": str(c), "match": "references", "open": True} for c in self.candidates
            ]
            return httpx.Response(200, json=found)
        if path.endswith("/decision"):
            return httpx.Response(201, json={})
        return httpx.Response(200, json=self._stored())

    def _stored(self) -> dict[str, Any]:
        kept = self.kept
        assert kept is not None
        return {
            "id": str(self.item_id),
            "source": kept.source,
            "external_id": kept.external_id,
            "sender": kept.sender,
            "subject": kept.subject,
            "received_at": "2026-12-08T18:05:00Z",
            "classification": None,
            "body": kept.body,
            "headers": [[n, v] for n, v in kept.headers],
            "attachments": [],
            "raw_sha256": None,
        }

    def run(self, item: InboundItem) -> FilterResult:
        http = httpx.Client(transport=httpx.MockTransport(self.handle), base_url="http://api")
        client = IntakeApiClient(http, api_key=SecretStr(API_KEYS[Role.FILTER]))
        (result,) = run_filter(ListSource(item), client)
        return result

    def decisions(self) -> list[Any]:
        return [body for _, path, body in self.calls if path.endswith("/decision")]


# --- r6: the exam ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExamEmail:
    """One email of the exam whose outcome `noise_reason` alone decides."""

    case: str
    folder: Path
    file: str
    outcome: str
    reason: str | None
    has_candidate: bool


NEW_SIGNAL_CASES = ("filter/18", "filter/26", "filter/27")
# filter/07 is a copy of filter/01 (its outcome comes from the stored original, not headers).
DECIDED_BY_THE_API = {"filter/07"}


def _case_name(folder: Path) -> str:
    return f"filter/{folder.name}" if folder.parent.name == "filter" else folder.name


def _exam_emails() -> list[ExamEmail]:
    folders = sorted(FIXTURES.glob("case_*")) + sorted((FIXTURES / "filter").glob("[0-9]*"))
    found: list[ExamEmail] = []
    for folder in folders:
        expected = load_expected(folder / "expected.json")
        name = _case_name(folder)
        if name not in DECIDED_BY_THE_API:
            found.extend(_decided_by_headers(name, folder, expected))
    return found


def _decided_by_headers(name: str, folder: Path, expected: Expected) -> list[ExamEmail]:
    if expected.filter:
        return [
            ExamEmail(name, folder, entry.file, entry.outcome, entry.reason, bool(entry.candidates))
            for entry in expected.filter
            if entry.run == 1 and entry.outcome in ("agent", "noise")
        ]
    decision = expected.decision
    if decision is None or decision.kind == "duplicate":
        return []
    outcome = "noise" if decision.kind == "noise" else "agent"
    has_candidate = decision.case is not None and decision.kind != "new_case"
    return [ExamEmail(name, folder, file, outcome, None, has_candidate) for file in expected.input]


EXAM_EMAILS = _exam_emails()


def read(exam: ExamEmail) -> InboundItem:
    """The email as `FolderSource` reads it from its exam folder."""
    names = sorted(p.name for p in exam.folder.glob("*.eml"))
    events = list(FolderSource(exam.folder).fetch_new())
    event = dict(zip(names, events, strict=True))[exam.file]
    assert isinstance(event, InboundItem)
    return event


@pytest.mark.parametrize(
    "exam",
    [e for e in EXAM_EMAILS if e.case in NEW_SIGNAL_CASES],
    ids=lambda e: f"{e.case}/{e.file}",
)
def test_r6_new_signal_exam_emails_give_the_expected_outcome_and_reason(exam: ExamEmail) -> None:
    reason = noise_reason(read(exam), has_candidate=exam.has_candidate)

    assert exam.outcome == "noise"
    assert reason == exam.reason


def test_r6_the_three_new_signal_exam_cases_are_all_checked() -> None:
    assert sorted({e.case for e in EXAM_EMAILS if e.case in NEW_SIGNAL_CASES}) == sorted(
        NEW_SIGNAL_CASES
    )


@pytest.mark.parametrize(
    "exam",
    [e for e in EXAM_EMAILS if e.case not in NEW_SIGNAL_CASES],
    ids=lambda e: f"{e.case}/{e.file}",
)
def test_r6_other_exam_emails_keep_their_expected_outcome(exam: ExamEmail) -> None:
    reason = noise_reason(read(exam), has_candidate=exam.has_candidate)

    assert ("noise" if reason is not None else "agent") == exam.outcome
    if exam.reason is not None:
        assert reason == exam.reason


@pytest.mark.db
@pytest.mark.parametrize("case", ["18", "26", "27"])
def test_r6_new_signal_exam_email_is_recorded_as_noise_through_the_real_api(
    case: str, client_as: Callable[[Role], TestClient], session: Session
) -> None:
    folder = FIXTURES / "filter" / case
    (entry,) = load_expected(folder / "expected.json").filter
    api = IntakeApiClient(client_as(Role.FILTER))

    (result,) = run_filter(FolderSource(folder), api)

    assert (result.outcome, result.reason) == ("noise", entry.reason)
    stored = session.scalars(select(InboundItemRecord)).one()
    assert stored.classification == "noise"
    assert stored.case_id is None
    types = session.scalars(select(Event.type)).all()
    assert sorted(types) == ["inbound_received", "noise_received"]
