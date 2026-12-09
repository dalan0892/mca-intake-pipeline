"""Implementer's unit tests of the code filter, against an in-memory fake of the API.

The acceptance tests of the step run against the real API and are written separately.
"""

import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import httpx
import pytest

from factories import ListSource
from mca_intake.adapters import (
    Attachment,
    InboundItem,
    IntakeApiClient,
    StoredEmail,
)
from mca_intake.core.filter import (
    REASON_LIMIT,
    FilterResult,
    noise_reason,
    run_filter,
    same_email,
)

CASE = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER_CASE = uuid.UUID("22222222-2222-2222-2222-222222222222")
AUTO_REPLY = (
    ("From", "mike@summitbridgefunding.example"),
    ("Subject", "Out of office until Dec 4"),
    ("Auto-Submitted", "auto-replied"),
    ("Precedence", "bulk"),
    ("X-Autoreply", "yes"),
)
PDF = Attachment("Nov.pdf", "application/pdf", b"%PDF-1.7")
CSV = Attachment("Nov.csv", "text/csv", b"date,amount")


def item(
    external_id: str = "<a@x>",
    headers: tuple[tuple[str, str], ...] = (),
    attachments: tuple[Attachment, ...] = (),
    part_types: tuple[str, ...] = (),
    subject: str = "",
) -> InboundItem:
    return InboundItem(
        source="folder",
        external_id=external_id,
        sender="mike@summitbridgefunding.example",
        received_at=datetime(2026, 12, 2, 14, 5, 44, tzinfo=UTC),
        message_id=external_id,
        headers=headers,
        attachments=attachments,
        part_types=part_types,
        subject=subject,
    )


@dataclass
class FakeApi:
    """Keeps emails by external_id, like the API's dedup, and records every request."""

    candidates: dict[str, list[uuid.UUID]] = field(default_factory=dict)
    classification: dict[uuid.UUID, str] = field(default_factory=dict)
    ids: dict[str, uuid.UUID] = field(default_factory=dict)
    external: dict[uuid.UUID, str] = field(default_factory=dict)
    kept: dict[uuid.UUID, dict[str, object]] = field(default_factory=dict)
    requests: list[tuple[str, str, object]] = field(default_factory=list)
    fail_on: str | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.requests.append((request.method, path, body))
        if self.fail_on and self.fail_on in path:
            return httpx.Response(500)
        if request.method == "POST" and path == "/inbound":
            return self._store(body)
        item_id = uuid.UUID(path.split("/")[2])
        if path.endswith("/candidates"):
            cases = self.candidates.get(self.external[item_id], [])
            return httpx.Response(
                200, json=[{"case_id": str(c), "match": "references", "open": True} for c in cases]
            )
        if path.endswith("/decision"):
            self.classification[item_id] = body["kind"]
            return httpx.Response(201, json={})
        answer = {"classification": self.classification.get(item_id), **self.kept[item_id]}
        return httpx.Response(200, json=answer)

    def _store(self, body: dict[str, object]) -> httpx.Response:
        external_id = str(body["external_id"])
        duplicate = external_id in self.ids
        item_id = self.ids.setdefault(external_id, uuid.uuid4())
        self.external[item_id] = external_id
        if not duplicate:
            self.kept[item_id] = {"headers": body["headers"], "attachments": body["attachments"]}
        return httpx.Response(
            200 if duplicate else 201, json={"id": str(item_id), "duplicate": duplicate}
        )

    def client(self) -> IntakeApiClient:
        transport = httpx.MockTransport(self.handle)
        return IntakeApiClient(httpx.Client(transport=transport, base_url="http://api"))


def run_fake(api: FakeApi, *items: InboundItem) -> list[FilterResult]:
    return run_filter(ListSource(*items), api.client())


def test_long_reason_is_cut_to_the_api_limit() -> None:
    headers = (("Auto-Submitted", "auto-replied"), ("X-Autoreply", "y" * 5000))
    reason = noise_reason(item(headers=headers), has_candidate=False)
    assert reason is not None
    assert len(reason) == REASON_LIMIT
    assert reason.startswith("Auto-Submitted: auto-replied; X-Autoreply: yyy")
    assert reason.endswith("y…")


def test_reason_at_the_limit_is_kept_whole() -> None:
    value = "y" * (REASON_LIMIT - len("X-Autoreply: "))
    reason = noise_reason(item(headers=(("X-Autoreply", value),)), has_candidate=False)
    assert reason == f"X-Autoreply: {value}"


@pytest.mark.parametrize(
    "header",
    [
        ("auto-submitted", "Auto-Generated; foo=bar"),
        ("X-Autorespond", ""),
        ("Precedence", " Auto_Reply "),
    ],
)
def test_each_auto_reply_signal_is_noise_even_with_a_case(header: tuple[str, str]) -> None:
    assert noise_reason(item(headers=(header,)), has_candidate=True) is not None


AUTO = ("Auto-Submitted", "auto-replied")
DSN_PARTS = ("multipart/report", "text/plain", "message/delivery-status", "text/plain")


def test_report_without_report_type_but_with_delivery_status_part_is_not_noise() -> None:
    headers = (AUTO, ("Content-Type", 'multipart/report; boundary="b"'))
    bounce = item(headers=headers, part_types=DSN_PARTS)
    assert noise_reason(bounce, has_candidate=False) is None


def test_delivery_status_part_inside_any_multipart_is_not_noise() -> None:
    headers = (AUTO, ("Content-Type", 'multipart/mixed; boundary="m"'))
    parts = ("multipart/mixed", "multipart/report", "text/plain", "message/delivery-status")
    assert noise_reason(item(headers=headers, part_types=parts), has_candidate=False) is None


def test_report_without_delivery_status_part_stays_noise() -> None:
    headers = (AUTO, ("Content-Type", 'multipart/report; boundary="b"'))
    parts = ("multipart/report", "text/plain", "text/rfc822-headers")
    assert noise_reason(item(headers=headers, part_types=parts), has_candidate=False) is not None


def test_read_receipt_without_delivery_status_part_stays_noise() -> None:
    headers = (
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", "multipart/report; report-type=disposition-notification"),
    )
    parts = ("multipart/report", "text/plain", "message/disposition-notification")
    assert noise_reason(item(headers=headers, part_types=parts), has_candidate=False) is not None


def test_delivery_status_as_the_whole_email_is_not_a_report_part() -> None:
    headers = (("Auto-Submitted", "auto-replied"),)
    bounce = item(headers=headers, part_types=("message/delivery-status", "text/plain"))
    assert noise_reason(bounce, has_candidate=False) is not None


def test_auto_response_suppress_alone_is_not_noise() -> None:
    # Exchange puts this header on ordinary mail too: without the subject of an automatic
    # reply it does not say the email is automatic.
    headers = (("X-Auto-Response-Suppress", "All"),)
    email = item(headers=headers, subject="Re: Marbleton Deli Corp")
    assert noise_reason(email, has_candidate=False) is None


def test_automatic_reply_subject_alone_is_not_noise() -> None:
    email = item(headers=(("From", "mike@x"),), subject="Automatic reply: Marbleton Deli Corp")
    assert noise_reason(email, has_candidate=False) is None


@pytest.mark.parametrize(
    "subject", ["Automatic reply: Marbleton Deli Corp", "  AUTOMATIC REPLY:Marbleton"]
)
def test_outlook_automatic_reply_is_noise_even_with_a_case(subject: str) -> None:
    email = item(headers=(("X-Auto-Response-Suppress", "All"),), subject=subject)
    assert noise_reason(email, has_candidate=True) == "X-Auto-Response-Suppress: All"


def test_outlook_reply_subject_must_start_with_automatic_reply() -> None:
    headers = (("X-Auto-Response-Suppress", "All"),)
    email = item(headers=headers, subject="Re: Automatic reply: Marbleton Deli Corp")
    assert noise_reason(email, has_candidate=False) is None


def test_exchange_out_of_office_reason_names_only_signal_headers_in_order() -> None:
    headers = (
        ("Subject", "Automatic reply: Marbleton Deli Corp"),
        ("X-Auto-Response-Suppress", "All"),
        ("X-MS-Exchange-Inbox-Rules-Loop", "mike@summitbridgefunding.example"),
        ("Auto-Submitted", "auto-replied"),
    )
    email = item(headers=headers, subject="Automatic reply: Marbleton Deli Corp")
    assert noise_reason(email, has_candidate=True) == (
        "X-Auto-Response-Suppress: All; Auto-Submitted: auto-replied"
    )


def test_icloud_vacation_reply_is_noise_even_with_a_case() -> None:
    email = item(headers=(("X-Apple-Action", " Vacation "),))
    assert noise_reason(email, has_candidate=True) == "X-Apple-Action:  Vacation "


def test_other_apple_action_is_not_noise() -> None:
    assert noise_reason(item(headers=(("X-Apple-Action", "FORWARD"),)), False) is None


READ_RECEIPT_REASON = "Content-Type: multipart/report; report-type=disposition-notification"
READ_RECEIPT_PARTS = ("multipart/report", "text/plain", "message/disposition-notification")


@pytest.mark.parametrize(
    "content_type",
    [
        'multipart/report; report-type=disposition-notification;\n\tboundary="b"',
        'Multipart/Report; boundary="b"; Report-Type="Disposition-Notification"',
    ],
)
def test_read_receipt_is_noise_even_with_a_case(content_type: str) -> None:
    email = item(headers=(("Content-Type", content_type),), part_types=READ_RECEIPT_PARTS)
    assert noise_reason(email, has_candidate=True) == READ_RECEIPT_REASON


def test_read_receipt_reason_keeps_header_order() -> None:
    headers = (
        ("Content-Type", "multipart/report; report-type=disposition-notification"),
        ("Auto-Submitted", "auto-replied"),
    )
    email = item(headers=headers, part_types=READ_RECEIPT_PARTS)
    assert noise_reason(email, has_candidate=False) == (
        f"{READ_RECEIPT_REASON}; Auto-Submitted: auto-replied"
    )


def test_read_receipt_with_an_attachment_is_not_noise() -> None:
    headers = (("Content-Type", "multipart/report; report-type=disposition-notification"),)
    email = item(headers=headers, attachments=(PDF,), part_types=READ_RECEIPT_PARTS)
    assert noise_reason(email, has_candidate=False) is None


def test_other_report_type_is_not_a_read_receipt() -> None:
    headers = (("Content-Type", "multipart/report; report-type=disposition-notifications"),)
    assert noise_reason(item(headers=headers), has_candidate=False) is None


@pytest.mark.parametrize(
    "content_type",
    [
        'multipart/report; x-report-type=disposition-notification; boundary="b"',
        'multipart/report; boundary="x; report-type=disposition-notification"',
    ],
)
def test_report_type_text_in_another_parameter_is_not_a_read_receipt(content_type: str) -> None:
    email = item(headers=(("Content-Type", content_type),), part_types=READ_RECEIPT_PARTS)
    assert noise_reason(email, has_candidate=False) is None


def test_read_receipt_report_type_may_be_single_quoted() -> None:
    content_type = "multipart/report; REPORT-TYPE='disposition-notification'"
    email = item(headers=(("Content-Type", content_type),), part_types=READ_RECEIPT_PARTS)
    assert noise_reason(email, has_candidate=False) == READ_RECEIPT_REASON


def test_malformed_content_type_parameter_is_not_a_read_receipt() -> None:
    malformed = "multipart/report; report-type=disposition-notification; x*" + "9" * 5000 + "=a"
    headers = (("Content-Type", "text/plain"), ("Content-Type", malformed))
    assert noise_reason(item(headers=headers), has_candidate=True) is None


def test_delivery_status_text_in_another_parameter_is_not_a_bounce() -> None:
    headers = (
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", "multipart/report; x-report-type=delivery-status"),
    )
    assert noise_reason(item(headers=headers), has_candidate=False) == (
        "Auto-Submitted: auto-replied"
    )


# run_filter
def test_new_email_without_signals_goes_to_agent_with_candidates() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE, OTHER_CASE]})

    (result,) = run_fake(api, item())

    assert result.outcome == "agent"
    assert result.reason == ""
    assert result.candidate_case_ids == (CASE, OTHER_CASE)
    assert not [r for r in api.requests if r[1].endswith("/decision")]


def test_noise_is_recorded_in_first_candidate_case() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE, OTHER_CASE]})

    (result,) = run_fake(api, item(headers=AUTO_REPLY))

    assert result.outcome == "noise"
    decision = next(body for _, path, body in api.requests if path.endswith("/decision"))
    assert decision == {
        "kind": "noise",
        "confidence": None,
        "case_id": str(CASE),
        "reason": result.reason,
    }


def test_noise_without_candidate_has_no_case() -> None:
    api = FakeApi()

    run_fake(api, item(headers=AUTO_REPLY))

    decision = next(body for _, path, body in api.requests if path.endswith("/decision"))
    assert isinstance(decision, dict)
    assert decision["case_id"] is None


def test_decided_duplicate_makes_no_further_calls() -> None:
    api = FakeApi()
    first = run_fake(api, item(headers=AUTO_REPLY))
    calls_before = len(api.requests)

    (again,) = run_fake(api, item(headers=AUTO_REPLY))

    assert again == replace(
        first[0], outcome="duplicate", reason="duplicate", candidate_case_ids=()
    )
    assert [r[1] for r in api.requests[calls_before:]] == [
        "/inbound",
        f"/inbound/{again.inbound_item_id}",
    ]


def test_rerun_of_a_stored_auto_reply_without_a_decision_records_noise() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE, OTHER_CASE]})
    api.client().store(item(headers=AUTO_REPLY))

    (again,) = run_fake(api, item(headers=AUTO_REPLY))

    assert (again.outcome, again.candidate_case_ids) == ("noise", (CASE, OTHER_CASE))
    decisions = [body for _, path, body in api.requests if path.endswith("/decision")]
    assert decisions == [
        {"kind": "noise", "confidence": None, "case_id": str(CASE), "reason": again.reason}
    ]


@pytest.mark.parametrize(
    "copy_headers",
    [AUTO_REPLY[:-1], AUTO_REPLY[::-1], (*AUTO_REPLY[:-1], ("X-Autoreply", "no"))],
)
def test_undecided_copy_with_other_headers_goes_to_the_agent(
    copy_headers: tuple[tuple[str, str], ...],
) -> None:
    api = FakeApi()
    api.client().store(item(headers=AUTO_REPLY))

    (again,) = run_fake(api, item(headers=copy_headers))

    assert (again.outcome, again.reason) == ("agent", "")
    assert not [path for _, path, _ in api.requests if path.endswith("/decision")]


def test_undecided_copy_with_added_auto_reply_signs_goes_to_the_agent() -> None:
    api = FakeApi()
    api.client().store(item(headers=AUTO_REPLY[:2]))

    (again,) = run_fake(api, item(headers=AUTO_REPLY))

    assert again.outcome == "agent"
    assert not [path for _, path, _ in api.requests if path.endswith("/decision")]


# Same email
STORED = StoredEmail(None, AUTO_REPLY, (PDF.sha256, CSV.sha256))


def test_same_headers_and_attachments_in_order_are_the_same_email() -> None:
    assert same_email(item(headers=AUTO_REPLY, attachments=(PDF, CSV)), STORED)


def test_without_headers_or_attachments_both_sides_are_the_same_email() -> None:
    assert same_email(item(), StoredEmail("noise", (), ()))


@pytest.mark.parametrize(
    "headers",
    [
        AUTO_REPLY[:-1],
        (*AUTO_REPLY, ("X-Extra", "1")),
        AUTO_REPLY[::-1],
        (*AUTO_REPLY[:-1], ("X-Autoreply", "Yes")),
        (*AUTO_REPLY[:-1], ("x-autoreply", "yes")),
        (),
    ],
)
def test_other_headers_are_another_email(headers: tuple[tuple[str, str], ...]) -> None:
    assert not same_email(item(headers=headers, attachments=(PDF, CSV)), STORED)


@pytest.mark.parametrize("attachments", [(CSV, PDF), (PDF,), (PDF, CSV, PDF), ()])
def test_other_attachments_are_another_email(attachments: tuple[Attachment, ...]) -> None:
    assert not same_email(item(headers=AUTO_REPLY, attachments=attachments), STORED)


def test_results_follow_source_order() -> None:
    api = FakeApi()

    results = run_fake(api, item("<b@x>"), item("<a@x>", headers=AUTO_REPLY))

    assert [(r.external_id, r.outcome) for r in results] == [("<b@x>", "agent"), ("<a@x>", "noise")]
