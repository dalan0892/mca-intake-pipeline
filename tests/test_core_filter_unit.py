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
from mca_intake.adapters import Attachment, InboundItem, IntakeApiClient
from mca_intake.core.filter import REASON_LIMIT, FilterResult, noise_reason, run_filter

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
        return httpx.Response(200, json={"classification": self.classification.get(item_id)})

    def _store(self, body: dict[str, object]) -> httpx.Response:
        external_id = str(body["external_id"])
        duplicate = external_id in self.ids
        item_id = self.ids.setdefault(external_id, uuid.uuid4())
        self.external[item_id] = external_id
        return httpx.Response(
            200 if duplicate else 201, json={"id": str(item_id), "duplicate": duplicate}
        )

    def client(self) -> IntakeApiClient:
        transport = httpx.MockTransport(self.handle)
        return IntakeApiClient(httpx.Client(transport=transport, base_url="http://api"))


def run(api: FakeApi, *items: InboundItem) -> list[FilterResult]:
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


def test_results_follow_source_order() -> None:
    api = FakeApi()

    results = run(api, item("<b@x>"), item("<a@x>", headers=AUTO_REPLY))

    assert [(r.external_id, r.outcome) for r in results] == [("<b@x>", "agent"), ("<a@x>", "noise")]
