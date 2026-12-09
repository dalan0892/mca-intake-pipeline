"""Implementer's unit tests of the filter's uploads and the same-email rule with raw hashes."""

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
import pytest

from factories import ListSource, sha256
from mca_intake.adapters import (
    ApiUnavailable,
    Attachment,
    InboundItem,
    IntakeApiClient,
    StoredEmail,
)
from mca_intake.core.filter import FilterResult, run_filter, same_email

RAW = b"From: a@x\r\nSubject: Hi\r\n\r\nHello"
PDF = Attachment("Nov.pdf", "application/pdf", b"%PDF-1.7")
CSV = Attachment("Nov.csv", "text/csv", b"date,amount")
HEADERS = (("From", "a@x"), ("Subject", "Hi"))


def item_with_files(raw: bytes = RAW, external_id: str = "<a@x>") -> InboundItem:
    return InboundItem(
        source="folder",
        external_id=external_id,
        sender="a@x",
        received_at=datetime(2026, 12, 2, 14, 5, tzinfo=UTC),
        message_id=external_id,
        headers=HEADERS,
        attachments=(PDF, CSV),
        raw=raw,
    )


@dataclass
class FakeApi:
    """Stores emails by external_id and files by hash; fails PUTs with `put_status`."""

    blobs: dict[str, bytes] = field(default_factory=dict)
    ids: dict[str, uuid.UUID] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    put_status: int | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if request.method == "PUT":
            if self.put_status is not None:
                return httpx.Response(self.put_status)
            self.blobs[path.rsplit("/", 1)[1]] = request.content
            return httpx.Response(201, json={})
        if request.method == "POST" and path == "/inbound":
            body = json.loads(request.content)
            assert body.get("raw_sha256") is None or body["raw_sha256"] in self.blobs
            assert all(a["sha256"] in self.blobs for a in body["attachments"])
            item_id = self.ids.setdefault(body["external_id"], uuid.uuid4())
            return httpx.Response(201, json={"id": str(item_id), "duplicate": False})
        return httpx.Response(200, json=[])

    def client(self) -> IntakeApiClient:
        transport = httpx.MockTransport(self.handle)
        return IntakeApiClient(httpx.Client(transport=transport, base_url="http://api"))


def test_files_are_uploaded_before_the_email_is_stored() -> None:
    api = FakeApi()

    [result] = run_filter(ListSource(item_with_files()), api.client())

    assert result.outcome == "agent"
    assert api.calls[:4] == [
        ("PUT", f"/blobs/{sha256(RAW)}"),
        ("PUT", f"/blobs/{PDF.sha256}"),
        ("PUT", f"/blobs/{CSV.sha256}"),
        ("POST", "/inbound"),
    ]
    assert api.blobs == {sha256(RAW): RAW, PDF.sha256: PDF.content, CSV.sha256: CSV.content}


def test_an_item_without_raw_uploads_only_its_attachments() -> None:
    api = FakeApi()

    run_filter(ListSource(item_with_files(raw=b"")), api.client())

    assert [c for c in api.calls if c[0] == "PUT"] == [
        ("PUT", f"/blobs/{PDF.sha256}"),
        ("PUT", f"/blobs/{CSV.sha256}"),
    ]


@pytest.mark.parametrize("status", [413, 422])
def test_a_refused_upload_quarantines_the_email_and_the_run_goes_on(status: int) -> None:
    api = FakeApi(put_status=status)

    results = run_filter(
        ListSource(item_with_files(), item_with_files(external_id="<b@x>")), api.client()
    )

    assert results == [
        FilterResult("<a@x>", None, "rejected", f"api_rejected_{status}", ()),
        FilterResult("<b@x>", None, "rejected", f"api_rejected_{status}", ()),
    ]
    assert ("POST", "/inbound") not in api.calls


def test_an_unavailable_storage_stops_the_run_before_storing() -> None:
    api = FakeApi(put_status=503)

    with pytest.raises(ApiUnavailable):
        run_filter(ListSource(item_with_files()), api.client())

    assert api.calls == [("PUT", f"/blobs/{sha256(RAW)}")]


def stored_with_raw(
    raw_sha256: str | None, headers: tuple[tuple[str, str], ...] = HEADERS
) -> StoredEmail:
    return StoredEmail(
        classification=None,
        headers=headers,
        attachment_sha256s=(PDF.sha256, CSV.sha256),
        raw_sha256=raw_sha256,
    )


def test_same_raw_hash_is_the_same_email_whatever_the_headers() -> None:
    assert same_email(item_with_files(), stored_with_raw(sha256(RAW), headers=(("X", "y"),)))


def test_another_raw_hash_is_a_copy_even_with_equal_headers() -> None:
    assert not same_email(item_with_files(), stored_with_raw(sha256(b"other")))


def test_without_a_stored_raw_hash_headers_and_attachments_decide() -> None:
    assert same_email(item_with_files(), stored_with_raw(None))
    assert not same_email(item_with_files(), stored_with_raw(None, headers=(("X", "y"),)))


def test_without_a_raw_email_headers_and_attachments_decide() -> None:
    assert same_email(item_with_files(raw=b""), stored_with_raw(sha256(b"other")))
