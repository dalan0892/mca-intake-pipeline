"""Implementer's unit tests of the intake API client: request shape and error handling."""

import json
import uuid
from datetime import UTC, datetime

import httpx
import pytest

from mca_intake.adapters import (
    ApiRejected,
    ApiUnavailable,
    Attachment,
    InboundItem,
    IntakeApiClient,
    IntakeApiError,
)
from mca_intake.adapters.intake_api import inbound_payload

ITEM = InboundItem(
    source="folder",
    external_id="<a@x>",
    sender="mike@summitbridgefunding.example",
    received_at=datetime(2026, 12, 1, 15, 12, 37, tzinfo=UTC),
    body="Hi",
    thread_key="<a@x>",
    attachments=(Attachment("App.pdf", "application/pdf", b"%PDF"),),
    message_id="<a@x>",
    references=("<r@x>",),
    subject="New Submission",
    headers=(("Subject", "New Submission"),),
)


def client(handler: httpx.MockTransport) -> IntakeApiClient:
    return IntakeApiClient(httpx.Client(transport=handler, base_url="http://api"))


def test_payload_has_every_field_and_attachments_without_bytes() -> None:
    payload = inbound_payload(ITEM)

    assert payload == {
        "source": "folder",
        "external_id": "<a@x>",
        "message_id": "<a@x>",
        "in_reply_to": None,
        "references": ["<r@x>"],
        "thread_key": "<a@x>",
        "sender": "mike@summitbridgefunding.example",
        "subject": "New Submission",
        "body": "Hi",
        "received_at": "2026-12-01T15:12:37+00:00",
        "headers": [["Subject", "New Submission"]],
        "attachments": [
            {
                "filename": "App.pdf",
                "content_type": "application/pdf",
                "size": 4,
                "sha256": ITEM.attachments[0].sha256,
            }
        ],
    }
    json.dumps(payload)


def test_store_parses_id_and_duplicate() -> None:
    item_id = uuid.uuid4()
    api = client(
        httpx.MockTransport(
            lambda r: httpx.Response(200, json={"id": str(item_id), "duplicate": True})
        )
    )

    stored = api.store(ITEM)

    assert (stored.id, stored.duplicate) == (item_id, True)


def test_classification_reads_the_stored_email() -> None:
    api = client(httpx.MockTransport(lambda r: httpx.Response(200, json={"classification": None})))

    assert api.classification(uuid.uuid4()) is None


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(409, json={"detail": "x"}), "409"),
        (httpx.Response(200, text="not json"), "not JSON"),
        (httpx.Response(200, json={"id": "nope"}), "unexpected response"),
        (httpx.Response(204), "unexpected response"),
    ],
)
def test_bad_answers_raise_intake_api_error(response: httpx.Response, message: str) -> None:
    api = client(httpx.MockTransport(lambda r: response))

    with pytest.raises(IntakeApiError, match=message):
        api.store(ITEM)


@pytest.mark.parametrize("response", [httpx.Response(200, json={}), httpx.Response(200, json=[])])
def test_classification_without_the_field_is_an_error(response: httpx.Response) -> None:
    api = client(httpx.MockTransport(lambda r: response))

    with pytest.raises(IntakeApiError, match="unexpected response"):
        api.classification(uuid.uuid4())


def test_another_client_error_is_a_fault() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop", request=request)

    with pytest.raises(IntakeApiError) as raised:
        client(httpx.MockTransport(handler)).store(ITEM)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)
