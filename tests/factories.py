"""Test data shared by the test files: API keys, request bodies, seeded rows and sources.

Factories only build inputs. They know the shape of the API's requests and of the database
rows, never how the application handles them, and they hold no assertions about behaviour
(a seed's own request must succeed, so `post_inbound` checks for 201). A test file that needs
other defaults passes them as keyword arguments or wraps a factory in a short helper of its own.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from mca_intake.adapters import InboundItem
from mca_intake.config import Settings
from mca_intake.db.models import Case, CaseFlag, CaseThread, Document, InboundItemRecord
from mca_intake.domain import Role

FIXTURES = Path(__file__).resolve().parent / "fixtures"
"""The exam emails, one folder per intake case."""

SENDER = "mike@summitbridge.example"
RECEIVED_AT = "2026-12-04T13:47:00Z"


def new_message_id(domain: str = "mail.gmail.com") -> str:
    """A fresh, unique Message-ID in angle brackets."""
    return f"<{uuid.uuid4()}@{domain}>"


# --- API keys ------------------------------------------------------------------------------

API_KEYS: dict[Role, str] = {
    Role.FILTER: "test-key-of-the-filter-role-0000000000",
    Role.AGENT: "test-key-of-the-agent-role-11111111111",
    Role.HUMAN: "test-key-of-the-human-role-22222222222",
}
"""The key of each role in the test settings: known, distinct and at least 32 characters."""


def api_settings() -> Settings:
    """Settings with the three known role keys and nothing read from `.env`.

    It takes no arguments, so it can itself override `get_settings`.
    """
    return blob_settings(None)


def blob_settings(blob_dir: Path | None, *, blob_max_bytes: int | None = None) -> Settings:
    """`api_settings()` with files in `blob_dir` and a size limit of `blob_max_bytes` (when given).

    To override `get_settings` with it, wrap it: `lambda: settings`.
    """
    settings = Settings(
        _env_file=None,
        api_key_filter=SecretStr(API_KEYS[Role.FILTER]),
        api_key_agent=SecretStr(API_KEYS[Role.AGENT]),
        api_key_human=SecretStr(API_KEYS[Role.HUMAN]),
    )
    if blob_dir is not None:
        settings = settings.model_copy(update={"blob_dir": blob_dir})
    if blob_max_bytes is not None:
        settings = settings.model_copy(update={"blob_max_bytes": blob_max_bytes})
    return settings


def bearer(role: Role | str) -> dict[str, str]:
    """The `Authorization` header that makes a request on behalf of `role`."""
    return {"Authorization": f"Bearer {API_KEYS[Role(role)]}"}


# --- request bodies ------------------------------------------------------------------------


def attachment(
    name: str, sha: str, content_type: str = "application/pdf", *, size: int = 100
) -> dict[str, Any]:
    """One attachment of an inbound email, as a source adapter posts it."""
    return {"filename": name, "content_type": content_type, "size": size, "sha256": sha}


def email(**fields: Any) -> dict[str, Any]:
    """The body of `POST /inbound`: a folder email with a fresh Message-ID, plus `fields`."""
    message_id = new_message_id()
    body: dict[str, Any] = {
        "source": "folder",
        "external_id": message_id,
        "message_id": message_id,
        "sender": SENDER,
        "received_at": RECEIVED_AT,
    }
    body.update(fields)
    return body


def post_inbound(client: TestClient, body: dict[str, Any]) -> str:
    """Store an email through `POST /inbound` and return its id."""
    response = client.post("/inbound", json=body)
    assert response.status_code == 201, response.text
    item_id: str = response.json()["id"]
    return item_id


def post_email(client: TestClient, **fields: Any) -> str:
    """Store `email(**fields)` through the API and return its id."""
    return post_inbound(client, email(**fields))


# --- rows seeded straight into the database ------------------------------------------------


def _set(**values: object) -> dict[str, object]:
    """The given column values, leaving out those that are None so the database default holds."""
    return {name: value for name, value in values.items() if value is not None}


def seed_case(  # noqa: PLR0913 - one keyword per column a test may set
    session: Session,
    *,
    status: str = "in_progress",
    source: str = "folder",
    sender: str = SENDER,
    company_name: str | None = None,
    thread_key: str | None = None,
    thread_source: str | None = None,
    updated_at: datetime | None = None,
) -> uuid.UUID:
    """Commit a case; with `thread_key` it also gets that thread in `case_threads`.

    The thread's source is the case's own unless `thread_source` names another.
    """
    case = Case(
        source=source,
        status=status,
        sender=sender,
        company_name=company_name,
        thread_key=thread_key,
        **_set(updated_at=updated_at),
    )
    session.add(case)
    session.flush()
    if thread_key is not None:
        session.add(
            CaseThread(case_id=case.id, source=thread_source or source, thread_key=thread_key)
        )
    session.commit()
    return case.id


def seed_email(  # noqa: PLR0913 - one keyword per column a test may set
    session: Session,
    *,
    source: str = "folder",
    external_id: str | None = None,
    message_id: str | None = None,
    sender: str = SENDER,
    received_at: datetime = datetime(2026, 12, 4, tzinfo=UTC),
    thread_key: str | None = None,
    in_reply_to: str | None = None,
    references: list[str] | None = None,
    subject: str | None = None,
    classification: str | None = None,
    case_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Commit a stored email without going through the API.

    The external id is a fresh Message-ID, and the Message-ID is the external id, unless given.
    """
    external_id = external_id or new_message_id()
    record = InboundItemRecord(
        source=source,
        external_id=external_id,
        message_id=message_id or external_id,
        sender=sender,
        received_at=received_at,
        thread_key=thread_key,
        in_reply_to=in_reply_to,
        classification=classification,
        case_id=case_id,
        **_set(references=references, subject=subject),
    )
    session.add(record)
    session.commit()
    return record.id


def seed_document(
    session: Session,
    case_id: uuid.UUID | str,
    *,
    filename: str = "doc.pdf",
    sha256: str | None = None,
    document_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
) -> uuid.UUID:
    """Commit a PDF document of the case; a random sha256 unless one is given."""
    document = Document(
        case_id=uuid.UUID(str(case_id)),
        filename=filename,
        content_type="application/pdf",
        sha256=sha256 or uuid.uuid4().hex * 2,
        **_set(id=document_id, created_at=created_at),
    )
    session.add(document)
    session.commit()
    return document.id


def seed_flag(  # noqa: PLR0913 - one keyword per column a test may set
    session: Session,
    case_id: uuid.UUID | str | None,
    *,
    kind: str = "missing_statement",
    severity: str = "soft",
    inbound_item_id: uuid.UUID | str | None = None,
    flag_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
    resolved_at: datetime | None = None,
    resolved_by: str | None = None,
) -> uuid.UUID:
    """Commit a flag raised by the filter, with or without a case; open unless resolved."""
    flag = CaseFlag(
        case_id=uuid.UUID(str(case_id)) if case_id else None,
        inbound_item_id=uuid.UUID(str(inbound_item_id)) if inbound_item_id else None,
        kind=kind,
        severity=severity,
        created_by="filter",
        reason="",
        resolved_at=resolved_at,
        resolved_by=resolved_by,
        **_set(id=flag_id, created_at=created_at),
    )
    session.add(flag)
    session.commit()
    return flag.id


# --- sources -------------------------------------------------------------------------------


class ListSource:
    """A `Source` that yields the given items in order."""

    name = "folder"

    def __init__(self, *items: InboundItem) -> None:
        self.items = items

    def fetch_new(self) -> Iterator[InboundItem]:
        """The items, in the order they were given."""
        yield from self.items
