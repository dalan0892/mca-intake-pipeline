"""Implementer's unit tests of the intake API client: request shape and error handling."""

from datetime import UTC, datetime

import httpx
import pytest

from factories import mock_api
from mca_intake.adapters import (
    ApiRejected,
    ApiUnavailable,
    Attachment,
    InboundItem,
    IntakeApiError,
)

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
    api = mock_api(lambda r: response)

    with pytest.raises(IntakeApiError, match=message):
        api.store(ITEM)


def test_another_client_error_is_a_fault() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop", request=request)

    with pytest.raises(IntakeApiError) as raised:
        mock_api(handler).store(ITEM)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)
