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
    StoredEmail,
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


STORED_ANSWER: dict[str, object] = {
    "id": "ignored",
    "classification": "noise",
    "headers": [["Subject", "Hi"], ["X-Autoreply", "yes"]],
    "attachments": [{"sha256": "b" * 64, "filename": "b.pdf"}, {"sha256": "a" * 64}],
}


def test_stored_email_reads_class_headers_and_attachment_hashes_in_order() -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json=STORED_ANSWER)

    item_id = uuid.uuid4()
    stored = client(httpx.MockTransport(answer)).stored_email(item_id)

    assert stored == StoredEmail(
        classification="noise",
        headers=(("Subject", "Hi"), ("X-Autoreply", "yes")),
        attachment_sha256s=("b" * 64, "a" * 64),
    )
    assert seen == [f"GET /inbound/{item_id}"]


def test_stored_email_of_an_undecided_email_has_no_class() -> None:
    body = {"classification": None, "headers": [], "attachments": []}
    api = client(httpx.MockTransport(lambda r: httpx.Response(200, json=body)))

    assert api.stored_email(uuid.uuid4()) == StoredEmail(None, (), ())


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


@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        None,
        {"headers": [], "attachments": []},
        {"classification": None, "attachments": []},
        {"classification": None, "headers": []},
        {"classification": None, "headers": [["Subject"]], "attachments": []},
        {"classification": None, "headers": "Subject: Hi", "attachments": []},
        {"classification": None, "headers": [], "attachments": [{"filename": "a.pdf"}]},
        {"classification": None, "headers": [], "attachments": ["abc"]},
    ],
)
def test_stored_email_of_the_wrong_shape_is_an_error(body: object) -> None:
    api = client(httpx.MockTransport(lambda r: httpx.Response(200, json=body)))

    with pytest.raises(IntakeApiError, match="unexpected response"):
        api.stored_email(uuid.uuid4())


def test_another_client_error_is_a_fault() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop", request=request)

    with pytest.raises(IntakeApiError) as raised:
        client(httpx.MockTransport(handler)).store(ITEM)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)
