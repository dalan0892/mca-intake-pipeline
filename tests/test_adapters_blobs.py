"""Implementer's unit tests of raw emails in the adapters and the client's `put_blob`."""

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from factories import FIXTURES
from mca_intake.adapters import ApiRejected, ApiUnavailable, InboundItem, IntakeApiClient
from mca_intake.adapters.folder import parse_eml
from mca_intake.adapters.intake_api import inbound_payload

RAW = b"From: a@x\r\nSubject: Hi\r\n\r\nHello"
SHA = hashlib.sha256(RAW).hexdigest()
ITEM = InboundItem(
    source="folder",
    external_id="<a@x>",
    sender="a@x",
    received_at=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
    raw=RAW,
)


def client(handler: httpx.MockTransport) -> IntakeApiClient:
    return IntakeApiClient(httpx.Client(transport=handler, base_url="http://api"))


def test_raw_sha256_is_the_hash_of_the_raw_bytes() -> None:
    assert ITEM.raw_sha256 == SHA


def test_an_item_without_raw_has_no_raw_sha256() -> None:
    no_raw = InboundItem(
        source="form", external_id="f1", sender="a@x", received_at=ITEM.received_at
    )
    assert no_raw.raw_sha256 is None
    assert "raw_sha256" not in inbound_payload(no_raw)


def test_raw_bytes_are_not_in_the_repr() -> None:
    assert "Hello" not in repr(ITEM)


def test_payload_carries_raw_sha256_but_not_the_bytes() -> None:
    payload = inbound_payload(ITEM)

    assert payload["raw_sha256"] == SHA
    assert "raw" not in payload


def test_parse_eml_keeps_the_file_bytes() -> None:
    path: Path = FIXTURES / "case_01" / "01_submission.eml"

    item = parse_eml(path, source="folder")

    assert item.raw == path.read_bytes()
    assert item.raw_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_put_blob_sends_the_bytes_as_octet_stream() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"sha256": SHA, "created": True})

    client(httpx.MockTransport(handle)).put_blob(SHA, RAW)

    [request] = seen
    assert (request.method, request.url.path) == ("PUT", f"/blobs/{SHA}")
    assert request.content == RAW
    assert request.headers["content-type"] == "application/octet-stream"


@pytest.mark.parametrize("status", [413, 422])
def test_put_blob_refused_is_api_rejected_without_content(status: int) -> None:
    api = client(httpx.MockTransport(lambda _: httpx.Response(status, text="Hello")))

    with pytest.raises(ApiRejected) as raised:
        api.put_blob(SHA, RAW)

    assert raised.value.status == status
    assert str(raised.value) == f"PUT /blobs/{SHA}: {status}"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_put_blob_server_trouble_is_api_unavailable(status: int) -> None:
    api = client(httpx.MockTransport(lambda _: httpx.Response(status)))

    with pytest.raises(ApiUnavailable):
        api.put_blob(SHA, RAW)


def test_put_blob_network_error_is_api_unavailable() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ApiUnavailable):
        client(httpx.MockTransport(fail)).put_blob(SHA, RAW)


def test_stored_email_reads_raw_sha256() -> None:
    answer: dict[str, object] = {
        "classification": None,
        "headers": [],
        "attachments": [],
        "raw_sha256": SHA,
    }
    api = client(httpx.MockTransport(lambda _: httpx.Response(200, json=answer)))

    assert api.stored_email(uuid.uuid4()).raw_sha256 == SHA
