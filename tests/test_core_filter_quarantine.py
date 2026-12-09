"""Unit tests of the filter's quarantine: refused emails are set aside, the run goes on."""

import json
import logging
import uuid
from collections.abc import Iterator

import httpx
import pytest

from mca_intake.adapters import (
    InboundItem,
    IntakeApiClient,
    SourceReject,
)
from mca_intake.core.filter import run_filter


class EventSource:
    """A source that yields the given items and rejects in order."""

    name = "folder"

    def __init__(self, *events: InboundItem | SourceReject) -> None:
        self.events = events

    def fetch_new(self) -> Iterator[InboundItem | SourceReject]:
        yield from self.events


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
