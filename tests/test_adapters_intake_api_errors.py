"""Unit tests of how the intake API client sorts failures: refused, unavailable, or a fault."""

from datetime import UTC, datetime

import httpx
import pytest

from mca_intake.adapters import (
    ApiRejected,
    ApiUnavailable,
    InboundItem,
    IntakeApiClient,
    IntakeApiError,
)
from mca_intake.errors import PermanentError, TransientError

ITEM = InboundItem(
    source="folder",
    external_id="<a@x>",
    sender="a@x.example",
    received_at=datetime(2026, 12, 1, tzinfo=UTC),
    subject="private subject",
    body="private body",
)


def client(handler: httpx.MockTransport) -> IntakeApiClient:
    return IntakeApiClient(httpx.Client(transport=handler, base_url="http://api.test"))


def answering(status: int) -> IntakeApiClient:
    return client(httpx.MockTransport(lambda r: httpx.Response(status, json={"detail": "x"})))


def raising(error: type[httpx.TransportError]) -> IntakeApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error("boom", request=request)

    return client(httpx.MockTransport(handler))


@pytest.mark.parametrize("status", [409, 422])
def test_409_and_422_reject_the_email_for_good(status: int) -> None:
    with pytest.raises(ApiRejected) as raised:
        answering(status).store(ITEM)

    assert raised.value.status == status
    assert isinstance(raised.value, PermanentError)
    assert isinstance(raised.value, IntakeApiError)
    assert str(raised.value) == f"POST /inbound: {status}"


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_429_and_5xx_mean_the_api_is_unavailable(status: int) -> None:
    with pytest.raises(ApiUnavailable) as raised:
        answering(status).store(ITEM)

    assert isinstance(raised.value, TransientError)
    assert isinstance(raised.value, IntakeApiError)
    assert str(raised.value) == f"POST /inbound: {status}"


@pytest.mark.parametrize("status", [300, 400, 401, 403, 404, 405, 413])
def test_other_statuses_are_a_fault_neither_rejected_nor_unavailable(status: int) -> None:
    with pytest.raises(IntakeApiError) as raised:
        answering(status).store(ITEM)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)


@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ReadError]
)
def test_network_errors_and_timeouts_mean_the_api_is_unavailable(
    error: type[httpx.TransportError],
) -> None:
    with pytest.raises(ApiUnavailable, match=rf"POST /inbound: {error.__name__}"):
        raising(error).store(ITEM)


def test_another_client_error_is_a_fault() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop", request=request)

    with pytest.raises(IntakeApiError) as raised:
        client(httpx.MockTransport(handler)).store(ITEM)

    assert not isinstance(raised.value, ApiRejected | ApiUnavailable)


def test_errors_never_carry_the_response_body_or_the_email() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "private subject private body"})

    with pytest.raises(ApiRejected) as raised:
        client(httpx.MockTransport(handler)).store(ITEM)

    assert "private" not in str(raised.value)
