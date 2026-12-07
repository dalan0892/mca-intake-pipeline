"""Unit tests of the intake API client's key: sent as Bearer, never in errors or logs."""

import json
import logging
import uuid

import httpx
import pytest
from pydantic import SecretStr

from mca_intake.adapters.intake_api import IntakeApiClient, IntakeApiError, intake_api_client

KEY = "secret-key-" + "x" * 40


def recording(status: int, seen: list[httpx.Request]) -> httpx.MockTransport:
    """A transport that records each request and answers `status` with an empty body."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    return httpx.MockTransport(handler)


def test_the_client_sends_its_key_and_no_author(caplog: pytest.LogCaptureFixture) -> None:
    seen: list[httpx.Request] = []
    client = intake_api_client("http://api.test", SecretStr(KEY), transport=recording(201, seen))
    with caplog.at_level(logging.DEBUG):
        client.record_noise(uuid.uuid4(), None, "auto-reply")
    client.close()
    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"
    assert "decided_by" not in json.loads(seen[0].content)
    assert KEY not in caplog.text


def test_an_error_does_not_show_the_key() -> None:
    seen: list[httpx.Request] = []
    client = intake_api_client("http://api.test", SecretStr(KEY), transport=recording(401, seen))
    with pytest.raises(IntakeApiError) as error:
        client.record_noise(uuid.uuid4(), None, "auto-reply")
    assert str(error.value).endswith(": 401")
    assert KEY not in str(error.value)
    assert KEY not in repr(client.__dict__)


def test_a_client_without_a_key_sends_the_headers_of_its_http_client() -> None:
    seen: list[httpx.Request] = []
    http = httpx.Client(
        base_url="http://api.test",
        transport=recording(201, seen),
        headers={"Authorization": "Bearer own"},
    )
    IntakeApiClient(http).record_noise(uuid.uuid4(), None, "")
    assert seen[0].headers["Authorization"] == "Bearer own"
