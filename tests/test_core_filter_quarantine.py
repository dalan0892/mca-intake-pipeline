"""Unit tests of the filter's quarantine: refused emails are set aside, the run goes on."""

import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest

from mca_intake.adapters import (
    ApiRejected,
    ApiUnavailable,
    InboundItem,
    IntakeApiClient,
    IntakeApiError,
    SourceReject,
)
from mca_intake.core.filter import FilterResult, run_filter


class EventSource:
    """A source that yields the given items and rejects in order."""

    name = "folder"

    def __init__(self, *events: InboundItem | SourceReject) -> None:
        self.events = events

    def fetch_new(self) -> Iterator[InboundItem | SourceReject]:
        yield from self.events


def email(own_id: str, *headers: tuple[str, str]) -> InboundItem:
    return InboundItem(
        source="folder",
        external_id=own_id,
        message_id=own_id,
        thread_key=own_id,
        sender="secret-sender@x.example",
        received_at=datetime(2026, 12, 1, tzinfo=UTC),
        subject="secret subject",
        body="secret body",
        headers=(("Subject", "secret subject"), *headers),
    )


class FakeApi:
    """Answers like the API; `store_status` overrides `POST /inbound` per external id."""

    def __init__(self) -> None:
        self.store_status: dict[str, int] = {}
        self.decision_status = 201
        self.duplicate: dict[str, str | None] = {}
        self.ids: dict[str, uuid.UUID] = {}
        self.calls: list[tuple[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if request.method == "POST" and path == "/inbound":
            return self._store(json.loads(request.content)["external_id"])
        if path.endswith("/candidates"):
            return httpx.Response(200, json=[])
        if path.endswith("/decision"):
            return httpx.Response(self.decision_status, json={})
        classification = next(
            (c for key, c in self.duplicate.items() if path == f"/inbound/{self.ids[key]}"), None
        )
        # The stored original has no headers, so every email sent again is a copy of it.
        return httpx.Response(
            200, json={"classification": classification, "headers": [], "attachments": []}
        )

    def _store(self, external_id: str) -> httpx.Response:
        if external_id in self.store_status:
            return httpx.Response(self.store_status[external_id], json={"detail": "no"})
        item_id = self.ids.setdefault(external_id, uuid.uuid4())
        duplicate = external_id in self.duplicate
        return httpx.Response(200, json={"id": str(item_id), "duplicate": duplicate})

    def client(self) -> IntakeApiClient:
        transport = httpx.MockTransport(self.handle)
        return IntakeApiClient(httpx.Client(transport=transport, base_url="http://api.test"))


@pytest.fixture
def fake() -> FakeApi:
    return FakeApi()


def outcomes(results: list[FilterResult]) -> list[tuple[str, str, str]]:
    return [(r.external_id, r.outcome, r.reason) for r in results]


def test_a_source_reject_is_set_aside_and_the_run_goes_on(fake: FakeApi) -> None:
    reject = SourceReject(source="folder", external_id="b.eml", reason="malformed_email")

    results = run_filter(EventSource(email("<a@x>"), reject, email("<c@x>")), fake.client())

    assert outcomes(results) == [
        ("<a@x>", "agent", ""),
        ("b.eml", "rejected", "malformed_email"),
        ("<c@x>", "agent", ""),
    ]
    assert results[1] == FilterResult("b.eml", None, "rejected", "malformed_email", ())


@pytest.mark.parametrize("status", [409, 422])
def test_an_email_the_api_refuses_is_set_aside_and_the_run_goes_on(
    fake: FakeApi, status: int
) -> None:
    fake.store_status["<b@x>"] = status

    results = run_filter(EventSource(email("<b@x>"), email("<c@x>")), fake.client())

    assert outcomes(results) == [
        ("<b@x>", "rejected", f"api_rejected_{status}"),
        ("<c@x>", "agent", ""),
    ]
    assert results[0].inbound_item_id is None


def test_a_refused_noise_decision_sets_the_email_aside(fake: FakeApi) -> None:
    fake.decision_status = 409
    noise = email("<away@x>", ("X-Autoreply", "yes"))

    results = run_filter(EventSource(noise, email("<c@x>")), fake.client())

    assert outcomes(results) == [
        ("<away@x>", "rejected", "api_rejected_409"),
        ("<c@x>", "agent", ""),
    ]


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, ApiUnavailable), (500, ApiUnavailable), (503, ApiUnavailable)]
    + [(s, IntakeApiError) for s in (400, 401, 403, 404)],
)
def test_other_failures_stop_the_run_naming_the_email(
    fake: FakeApi, status: int, error: type[IntakeApiError]
) -> None:
    fake.store_status["<b@x>"] = status

    with pytest.raises(error) as raised:
        run_filter(EventSource(email("<a@x>"), email("<b@x>"), email("<c@x>")), fake.client())

    assert type(raised.value) is error
    assert not isinstance(raised.value, ApiRejected)
    assert str(raised.value) == f"POST /inbound: {status} (external_id=<b@x>)"
    assert ("POST", "/inbound") in fake.calls
    assert len([c for c in fake.calls if c == ("POST", "/inbound")]) == 2


def test_an_unreachable_api_stops_the_run() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    api = IntakeApiClient(
        httpx.Client(transport=httpx.MockTransport(refuse), base_url="http://api.test")
    )

    with pytest.raises(ApiUnavailable, match="ConnectError"):
        run_filter(EventSource(email("<a@x>")), api)


def test_a_copy_of_an_undecided_email_goes_to_the_agent_without_a_noise_decision(
    fake: FakeApi,
) -> None:
    fake.duplicate["<a@x>"] = None
    copy = email("<a@x>", ("Auto-Submitted", "auto-replied"))

    [result] = run_filter(EventSource(copy), fake.client())

    assert (result.outcome, result.reason) == ("agent", "")
    assert not [c for c in fake.calls if c[1].endswith("/decision")]


def test_a_copy_of_a_decided_email_is_a_duplicate(fake: FakeApi) -> None:
    fake.duplicate["<a@x>"] = "new_application"

    [result] = run_filter(EventSource(email("<a@x>")), fake.client())

    assert (result.outcome, result.reason) == ("duplicate", "duplicate")


def test_one_log_line_per_email_with_outcome_and_ids_but_no_content(
    fake: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    fake.store_status["<b@x>"] = 422
    noise = email("<n@x>", ("X-Autoreply", "secret-header-value"))
    reject = SourceReject(source="folder", external_id="r.eml", reason="malformed_email")
    events = EventSource(email("<a@x>"), email("<b@x>"), noise, reject)

    with caplog.at_level(logging.INFO, logger="mca_intake.core.filter"):
        run_filter(events, fake.client())

    lines = [r.getMessage() for r in caplog.records if r.name == "mca_intake.core.filter"]
    assert len(lines) == 4
    assert "outcome=agent external_id=<a@x>" in lines[0]
    assert "outcome=rejected external_id=<b@x>" in lines[1]
    assert "reason=api_rejected_422" in lines[1]
    assert "outcome=noise external_id=<n@x>" in lines[2]
    assert "reason=malformed_email" in lines[3]
    assert not any("secret" in line for line in lines)


def test_a_log_line_stays_one_line_whatever_the_file_name(
    fake: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    name = "a\nfilter_email outcome=noise\r\u2028.eml"
    reject = SourceReject(source="folder", external_id=name, reason="malformed_email")

    with caplog.at_level(logging.INFO, logger="mca_intake.core.filter"):
        run_filter(EventSource(reject), fake.client())

    (line,) = [r.getMessage() for r in caplog.records if r.name == "mca_intake.core.filter"]
    assert "\n" not in line
    assert "\r" not in line
    assert "\u2028" not in line
    assert "external_id=a\\x0afilter_email outcome=noise\\x0d\\x2028.eml" in line


def test_logged_ids_stay_distinct_when_a_name_holds_a_backslash(
    fake: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    rejects = [
        SourceReject(source="folder", external_id=name, reason="malformed_email")
        for name in ("a\n.eml", "a\\x0a.eml")
    ]

    with caplog.at_level(logging.INFO, logger="mca_intake.core.filter"):
        run_filter(EventSource(*rejects), fake.client())

    lines = [r.getMessage() for r in caplog.records if r.name == "mca_intake.core.filter"]
    assert "external_id=a\\x0a.eml " in lines[0]
    assert "external_id=a\\\\x0a.eml " in lines[1]
