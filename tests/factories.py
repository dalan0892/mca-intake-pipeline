"""Test data shared by the test files: request bodies, seeded rows and sources.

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
from sqlalchemy.orm import Session

from mca_intake.adapters import InboundItem
from mca_intake.db.models import Case, CaseFlag, CaseThread, Document, InboundItemRecord

FIXTURES = Path(__file__).resolve().parent / "fixtures"
"""The exam emails, one folder per intake case."""

SENDER = "mike@summitbridge.example"
RECEIVED_AT = "2026-12-04T13:47:00Z"


def new_message_id(domain: str = "mail.gmail.com") -> str:
    """A fresh, unique Message-ID in angle brackets."""
    return f"<{uuid.uuid4()}@{domain}>"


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


def seed_case(
    session: Session,
    *,
    status: str = "in_progress",
    source: str = "folder",
    sender: str = SENDER,
    thread_key: str | None = None,
    thread_source: str | None = None,
    **fields: Any,
) -> uuid.UUID:
    """Commit a case; with `thread_key` it also gets that thread in `case_threads`.

    The thread's source is the case's own unless `thread_source` names another. Other columns
    of `cases` (`company_name`, `updated_at`, ...) come in through `fields`.
    """
    case = Case(source=source, status=status, sender=sender, thread_key=thread_key, **fields)
    session.add(case)
    session.flush()
    if thread_key is not None:
        session.add(
            CaseThread(case_id=case.id, source=thread_source or source, thread_key=thread_key)
        )
    session.commit()
    return case.id


def seed_email(session: Session, **fields: Any) -> uuid.UUID:
    """Commit a stored email without going through the API.

    The Message-ID is the external id unless `fields` gives its own.
    """
    values: dict[str, Any] = {
        "source": "folder",
        "external_id": new_message_id(),
        "sender": SENDER,
        "received_at": datetime(2026, 12, 4, tzinfo=UTC),
    }
    values.update(fields)
    values.setdefault("message_id", values["external_id"])
    record = InboundItemRecord(**values)
    session.add(record)
    session.commit()
    return record.id


def seed_document(session: Session, case_id: uuid.UUID | str, **fields: Any) -> uuid.UUID:
    """Commit a document of the case; a random sha256 unless `fields` gives one."""
    values: dict[str, Any] = {
        "filename": "doc.pdf",
        "content_type": "application/pdf",
        "sha256": uuid.uuid4().hex * 2,
    }
    values.update(fields)
    document = Document(case_id=uuid.UUID(str(case_id)), **values)
    session.add(document)
    session.commit()
    return document.id


def seed_flag(session: Session, case_id: uuid.UUID | str | None, **fields: Any) -> uuid.UUID:
    """Commit an open soft flag (`missing_statement` by the filter), with or without a case."""
    values: dict[str, Any] = {
        "kind": "missing_statement",
        "severity": "soft",
        "created_by": "filter",
        "reason": "",
    }
    values.update(fields)
    flag = CaseFlag(case_id=uuid.UUID(str(case_id)) if case_id else None, **values)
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
