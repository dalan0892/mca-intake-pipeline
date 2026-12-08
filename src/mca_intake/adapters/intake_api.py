"""HTTP client of our intake API: the only way code outside the API writes to the database.

Build a client with `intake_api_client(base_url, api_key)`, or pass your own `httpx.Client`
(a test client, say) and the key to `IntakeApiClient(http, api_key=...)`. The client sends
the key as `Authorization: Bearer <key>` on every call; the role of the key is the author of
what the call records. The key is never logged and never part of an error message.

Errors say what to do next: `ApiRejected` (409, 413, 422) refuses this email for good, so the
caller sets it aside; `ApiUnavailable` (network, timeout, 429, 5xx) may pass, so the caller
stops and tries again later; any other `IntakeApiError` (400, 401, 403, 404 ...) is a fault of
the configuration or the code. Error messages hold the method, the path and the status only,
never the response body or the email.
"""

import uuid
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, SecretStr, TypeAdapter, ValidationError

from mca_intake.adapters.base import InboundItem
from mca_intake.domain import DecisionKind
from mca_intake.errors import IntakeError, PermanentError, TransientError

REJECTED_STATUSES = frozenset({409, 413, 422})
"""Answers about the email itself: it is refused as it is, on every retry."""
TOO_MANY_REQUESTS = 429
OCTET_STREAM = "application/octet-stream"


class IntakeApiError(IntakeError):
    """The API answered with a status other than 2xx, or could not be reached."""


class ApiUnavailable(IntakeApiError, TransientError):  # noqa: N818 - names say what happened
    """The API could not be reached, timed out, or answered 429 or 5xx; retry later."""


class ApiRejected(IntakeApiError, PermanentError):  # noqa: N818 - names say what happened
    """The API refused the email itself (409, 413 or 422); `status` is the HTTP status."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


def status_error(call: str, status: int) -> IntakeApiError:
    """The error for a non-2xx answer of `call` (`METHOD /path`), by its status."""
    message = f"{call}: {status}"
    if status in REJECTED_STATUSES:
        return ApiRejected(message, status=status)
    if status == TOO_MANY_REQUESTS or status >= 500:
        return ApiUnavailable(message)
    return IntakeApiError(message)


@dataclass(frozen=True, slots=True)
class Stored:
    """Id of a stored email and whether the API already had it."""

    id: uuid.UUID
    duplicate: bool


@dataclass(frozen=True, slots=True)
class Candidate:
    """A candidate case for an email, as the API ranked it."""

    case_id: uuid.UUID
    match: str
    open: bool


@dataclass(frozen=True, slots=True)
class StoredEmail:
    """What the API keeps of a stored email: its decision class, headers and file hashes.

    `classification` is `None` while the email is undecided; `headers` are in their order and
    `attachment_sha256s` in attachment order. `raw_sha256` is the hash of the raw email, `None`
    when the source had none.
    """

    classification: str | None
    headers: tuple[tuple[str, str], ...]
    attachment_sha256s: tuple[str, ...]
    raw_sha256: str | None = None


class _StoredAttachment(BaseModel):
    sha256: str


class _StoredEmailAnswer(BaseModel):
    """The fields of `GET /inbound/{id}` the client reads; other fields are ignored."""

    classification: str | None
    headers: list[tuple[str, str]]
    attachments: list[_StoredAttachment]
    raw_sha256: str | None = None


_T = TypeVar("_T")

_STORED = TypeAdapter(Stored)
_CANDIDATES = TypeAdapter(list[Candidate])
_STORED_EMAIL = TypeAdapter(_StoredEmailAnswer)


def inbound_payload(item: InboundItem) -> dict[str, Any]:
    """Body of `POST /inbound` for an item: its fields as they are, files by their hash only.

    `raw_sha256` is sent only for an item with a raw email.
    """
    payload: dict[str, Any] = {
        "source": item.source,
        "external_id": item.external_id,
        "message_id": item.message_id,
        "in_reply_to": item.in_reply_to,
        "references": list(item.references),
        "thread_key": item.thread_key,
        "sender": item.sender,
        "subject": item.subject,
        "body": item.body,
        "received_at": item.received_at.isoformat(),
        "headers": [[name, value] for name, value in item.headers],
        "attachments": [
            {
                "filename": a.filename,
                "content_type": a.content_type,
                "size": a.size,
                "sha256": a.sha256,
            }
            for a in item.attachments
        ],
    }
    if item.raw_sha256 is not None:
        payload["raw_sha256"] = item.raw_sha256
    return payload


class IntakeApiClient:
    """Calls the intake API through the given `httpx.Client`, which sets the base URL.

    With `api_key`, every call carries it as a Bearer token; without one the `httpx.Client`
    must send the `Authorization` header itself.
    """

    def __init__(self, http: httpx.Client, *, api_key: SecretStr | None = None) -> None:
        self._http = http
        self._api_key = api_key

    def close(self) -> None:
        """Close the underlying `httpx.Client`."""
        self._http.close()

    def store(self, item: InboundItem) -> Stored:
        """Store an email (`POST /inbound`); a duplicate comes back with `duplicate=True`."""
        body = self._call("POST", "/inbound", json=inbound_payload(item))
        return self._parse(_STORED, body, "POST /inbound")

    def stored_email(self, item_id: uuid.UUID) -> StoredEmail:
        """A stored email's decision class, headers and file hashes (`GET /inbound/{id}`).

        Raises:
            IntakeApiError: the call failed, or the answer lacks these fields or has them in
                the wrong shape ("unexpected response").
        """
        path = f"/inbound/{item_id}"
        answer = self._parse(_STORED_EMAIL, self._call("GET", path), f"GET {path}")
        return StoredEmail(
            classification=answer.classification,
            headers=tuple(answer.headers),
            attachment_sha256s=tuple(a.sha256 for a in answer.attachments),
            raw_sha256=answer.raw_sha256,
        )

    def put_blob(self, sha256: str, data: bytes) -> None:
        """Store a file under its sha256 (`PUT /blobs/{sha256}`); a stored file is kept as is.

        Raises:
            ApiRejected: the file is too large (413) or does not have this sha256 (422).
            ApiUnavailable: the API could not be reached or answered 429 or 5xx.
        """
        self._call("PUT", f"/blobs/{sha256}", content=data)

    def candidates(self, item_id: uuid.UUID) -> list[Candidate]:
        """Candidate cases of a stored email, strongest first (`GET /inbound/{id}/candidates`)."""
        path = f"/inbound/{item_id}/candidates"
        return self._parse(_CANDIDATES, self._call("GET", path), f"GET {path}")

    def record_noise(self, item_id: uuid.UUID, case_id: uuid.UUID | None, reason: str) -> None:
        """Record the filter's noise decision (`POST /inbound/{id}/decision`)."""
        self._call(
            "POST",
            f"/inbound/{item_id}/decision",
            json={
                "kind": DecisionKind.NOISE.value,
                "confidence": None,
                "case_id": str(case_id) if case_id else None,
                "reason": reason,
            },
        )

    def _call(
        self, method: str, path: str, json: object = None, content: bytes | None = None
    ) -> object:
        headers = self._auth_headers()
        if content is not None:
            headers["Content-Type"] = OCTET_STREAM
        try:
            response = self._http.request(method, path, json=json, content=content, headers=headers)
        except httpx.TransportError as err:
            raise ApiUnavailable(f"{method} {path}: {type(err).__name__}") from err
        except httpx.HTTPError as err:
            raise IntakeApiError(f"{method} {path}: {type(err).__name__}") from err
        if not response.is_success:
            raise status_error(f"{method} {path}", response.status_code)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as err:
            raise IntakeApiError(f"{method} {path}: response is not JSON") from err

    def _auth_headers(self) -> dict[str, str]:
        if self._api_key is None:
            return {}
        return {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}

    @staticmethod
    def _parse(adapter: TypeAdapter[_T], value: object, call: str) -> _T:
        try:
            return adapter.validate_python(value)
        except ValidationError as err:
            raise IntakeApiError(f"{call}: unexpected response") from err


def intake_api_client(
    base_url: str,
    api_key: SecretStr,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 10.0,
) -> IntakeApiClient:
    """A client of the API at `base_url` that calls it with `api_key`; close it when done.

    `transport` replaces the network, for example with `httpx.MockTransport` in tests.
    """
    http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)
    return IntakeApiClient(http, api_key=api_key)
