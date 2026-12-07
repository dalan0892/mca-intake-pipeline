"""HTTP client of our intake API: the only way code outside the API writes to the database."""

import uuid
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from pydantic import TypeAdapter, ValidationError

from mca_intake.adapters.base import InboundItem
from mca_intake.domain import DecisionKind, Role
from mca_intake.errors import IntakeError


class IntakeApiError(IntakeError):
    """The API answered with a status other than 2xx, or could not be reached."""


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


_T = TypeVar("_T")

_STORED = TypeAdapter(Stored)
_CANDIDATES = TypeAdapter(list[Candidate])
_CLASSIFICATION: TypeAdapter[str | None] = TypeAdapter(str | None)


def inbound_payload(item: InboundItem) -> dict[str, Any]:
    """Body of `POST /inbound` for an item: its fields as they are, attachments without bytes."""
    return {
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


class IntakeApiClient:
    """Calls the intake API through the given `httpx.Client`, which sets the base URL."""

    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    def store(self, item: InboundItem) -> Stored:
        """Store an email (`POST /inbound`); a duplicate comes back with `duplicate=True`."""
        body = self._call("POST", "/inbound", json=inbound_payload(item))
        return self._parse(_STORED, body, "POST /inbound")

    def classification(self, item_id: uuid.UUID) -> str | None:
        """Decision class of a stored email (`GET /inbound/{id}`); `None` while undecided."""
        path = f"/inbound/{item_id}"
        body = self._call("GET", path)
        if not isinstance(body, dict) or "classification" not in body:
            raise IntakeApiError(f"GET {path}: unexpected response")
        return self._parse(_CLASSIFICATION, body["classification"], f"GET {path}")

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
                "decided_by": Role.FILTER.value,
                "confidence": None,
                "case_id": str(case_id) if case_id else None,
                "reason": reason,
            },
        )

    def _call(self, method: str, path: str, json: object = None) -> object:
        try:
            response = self._http.request(method, path, json=json)
        except httpx.HTTPError as err:
            raise IntakeApiError(f"{method} {path}: {type(err).__name__}") from err
        if not response.is_success:
            raise IntakeApiError(f"{method} {path}: {response.status_code}")
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as err:
            raise IntakeApiError(f"{method} {path}: response is not JSON") from err

    @staticmethod
    def _parse(adapter: TypeAdapter[_T], value: object, call: str) -> _T:
        try:
            return adapter.validate_python(value)
        except ValidationError as err:
            raise IntakeApiError(f"{call}: unexpected response") from err
