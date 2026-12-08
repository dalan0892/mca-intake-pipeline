"""Implementer's unit tests of the code filter, against an in-memory fake of the API.

The acceptance tests of the step run against the real API and are written separately.
"""

import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from factories import ListSource
from mca_intake.adapters import (
    Attachment,
    InboundItem,
    IntakeApiClient,
    IntakeApiError,
    StoredEmail,
)
from mca_intake.adapters.folder import parse_eml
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


def run(api: FakeApi, *items: InboundItem) -> list[FilterResult]:
    return run_filter(ListSource(*items), api.client())


# Noise by headers
def test_auto_reply_reason_lists_signal_headers_in_order() -> None:
    assert noise_reason(item(headers=AUTO_REPLY), has_candidate=True) == (
        "Auto-Submitted: auto-replied; Precedence: bulk; X-Autoreply: yes"
    )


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


def test_auto_submitted_no_is_not_a_signal() -> None:
    assert noise_reason(item(headers=(("Auto-Submitted", "No"),)), has_candidate=False) is None


@pytest.mark.parametrize(
    "header", [("List-Id", "<news.vendor>"), ("List-Unsubscribe", "<x>"), ("Precedence", "junk")]
)
def test_mailing_is_noise_only_without_a_candidate(header: tuple[str, str]) -> None:
    assert noise_reason(item(headers=(header,)), has_candidate=False) == f"{header[0]}: {header[1]}"
    assert noise_reason(item(headers=(header,)), has_candidate=True) is None


def test_email_with_attachments_is_never_noise() -> None:
    assert noise_reason(item(headers=AUTO_REPLY, attachments=(PDF,)), has_candidate=False) is None


def test_delivery_report_is_never_noise() -> None:
    headers = (
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", 'multipart/report; report-type="delivery-status"; boundary="b"'),
    )
    assert noise_reason(item(headers=headers), has_candidate=False) is None


def test_other_report_types_do_not_block_noise() -> None:
    headers = (
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", "multipart/report; report-type=disposition-notification"),
    )
    assert noise_reason(item(headers=headers), has_candidate=False) is not None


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


def test_report_type_matches_in_any_case() -> None:
    headers = (
        ("Auto-Submitted", "auto-replied"),
        ("Content-Type", "MULTIPART/REPORT; REPORT-TYPE=Delivery-Status"),
    )
    assert noise_reason(item(headers=headers), has_candidate=False) is None


def test_subject_alone_is_not_noise() -> None:
    headers = (("Subject", "Automatic reply: Out of office"),)
    assert noise_reason(item(headers=headers), has_candidate=False) is None


def test_auto_response_suppress_alone_is_not_noise() -> None:
    # Outlook and Exchange put this header on mail written by people: it asks the receiver not
    # to auto-reply, it does not say the email is automatic.
    headers = (("X-Auto-Response-Suppress", "All"), ("Subject", "Re: Marbleton Deli Corp"))
    assert noise_reason(item(headers=headers), has_candidate=False) is None


def test_exchange_out_of_office_reason_names_only_signal_headers() -> None:
    headers = (
        ("Subject", "Automatic reply: Marbleton Deli Corp"),
        ("X-Auto-Response-Suppress", "All"),
        ("X-MS-Exchange-Inbox-Rules-Loop", "mike@summitbridgefunding.example"),
        ("Auto-Submitted", "auto-replied"),
    )
    assert noise_reason(item(headers=headers), has_candidate=True) == "Auto-Submitted: auto-replied"


# run_filter
def test_new_email_without_signals_goes_to_agent_with_candidates() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE, OTHER_CASE]})

    (result,) = run(api, item())

    assert result.outcome == "agent"
    assert result.reason == ""
    assert result.candidate_case_ids == (CASE, OTHER_CASE)
    assert not [r for r in api.requests if r[1].endswith("/decision")]


def test_noise_is_recorded_in_first_candidate_case() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE, OTHER_CASE]})

    (result,) = run(api, item(headers=AUTO_REPLY))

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

    run(api, item(headers=AUTO_REPLY))

    decision = next(body for _, path, body in api.requests if path.endswith("/decision"))
    assert isinstance(decision, dict)
    assert decision["case_id"] is None


def test_decided_duplicate_makes_no_further_calls() -> None:
    api = FakeApi()
    first = run(api, item(headers=AUTO_REPLY))
    calls_before = len(api.requests)

    (again,) = run(api, item(headers=AUTO_REPLY))

    assert again == replace(
        first[0], outcome="duplicate", reason="duplicate", candidate_case_ids=()
    )
    assert [r[1] for r in api.requests[calls_before:]] == [
        "/inbound",
        f"/inbound/{again.inbound_item_id}",
    ]


def test_undecided_duplicate_is_filtered_again() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE]})
    run(api, item())

    (again,) = run(api, item())

    assert again.outcome == "agent"
    assert again.candidate_case_ids == (CASE,)


def test_rerun_of_a_stored_auto_reply_without_a_decision_records_noise() -> None:
    api = FakeApi(candidates={"<a@x>": [CASE, OTHER_CASE]})
    api.client().store(item(headers=AUTO_REPLY))

    (again,) = run(api, item(headers=AUTO_REPLY))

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

    (again,) = run(api, item(headers=copy_headers))

    assert (again.outcome, again.reason) == ("agent", "")
    assert not [path for _, path, _ in api.requests if path.endswith("/decision")]


def test_undecided_copy_with_added_auto_reply_signs_goes_to_the_agent() -> None:
    api = FakeApi()
    api.client().store(item(headers=AUTO_REPLY[:2]))

    (again,) = run(api, item(headers=AUTO_REPLY))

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

    results = run(api, item("<b@x>"), item("<a@x>", headers=AUTO_REPLY))

    assert [(r.external_id, r.outcome) for r in results] == [("<b@x>", "agent"), ("<a@x>", "noise")]


def test_api_error_stops_the_run_and_names_the_email() -> None:
    api = FakeApi(fail_on="/candidates")

    with pytest.raises(IntakeApiError, match=r"external_id=<a@x>") as error:
        run(api, item("<a@x>"), item("<b@x>"))

    assert "500" in str(error.value)
    assert [path for _, path, _ in api.requests].count("/inbound") == 1


def test_parsed_bounce_without_report_type_goes_to_the_agent(tmp_path: Path) -> None:
    path = tmp_path / "dsn.eml"
    path.write_bytes(
        b"From: MAILER-DAEMON@mx.harborlinecapital.example\n"
        b"Message-ID: <dsn-2@mx.harborlinecapital.example>\n"
        b"Auto-Submitted: auto-replied\n"
        b"MIME-Version: 1.0\n"
        b'Content-Type: multipart/report; boundary="b1"\n\n'
        b"--b1\nContent-Type: text/plain\n\nNot delivered.\n"
        b"--b1\nContent-Type: message/delivery-status\n\n"
        b"Reporting-MTA: dns; mx.harborlinecapital.example\n\n"
        b"Final-Recipient: rfc822; mike@summitbridgefunding.example\nAction: failed\n"
        b"--b1--\n"
    )
    bounce = parse_eml(path, source="folder")

    assert noise_reason(bounce, has_candidate=True) is None
