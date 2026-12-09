"""Test data shared by the test files: API keys, request bodies, seeded rows and sources.

Factories only build inputs. They know the shape of the API's requests and of the database
rows, never how the application handles them, and they hold no assertions about behaviour
(a seed's own request must succeed, so `post_inbound` checks for 201; `assert_invalid` is the
one shared check of an answer). A test file that needs other defaults passes them as keyword
arguments or wraps a factory in a short helper of its own. A helper two test files need lives
here; a fixture two test files need lives in `conftest.py`.
"""

import hashlib
import importlib.util
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import SecretStr
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from mca_intake.adapters import InboundItem
from mca_intake.adapters.folder import parse_eml
from mca_intake.adapters.intake_api import IntakeApiClient, inbound_payload
from mca_intake.api.inbound import InboundIn
from mca_intake.config import Settings
from mca_intake.db.models import (
    Case,
    CaseFlag,
    CaseThread,
    Document,
    Event,
    InboundAttachment,
    InboundItemRecord,
    Outbox,
)
from mca_intake.domain import Role

ROOT = Path(__file__).resolve().parent.parent
"""The repository's root folder."""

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


def settings_of(**values: Any) -> Settings:
    """Settings with the given values and nothing read from `.env`."""
    return Settings(_env_file=None, **values)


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


def raise_flag(client: TestClient, *, as_role: str = "agent", **fields: Any) -> Response:
    """`POST /flags` with the key of `as_role`, the author of the flag; `fields` override."""
    body: dict[str, Any] = {
        "case_id": None,
        "inbound_item_id": None,
        "kind": "missing_statement",
        "severity": "soft",
        "reason": "November statement missing",
    }
    body.update(fields)
    response: Response = client.post("/flags", json=body, headers=bearer(Role(as_role)))
    return response


def assert_invalid(response: Response) -> None:
    """The answer is a 422 with pydantic's list of errors."""
    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], list)


# --- rows seeded straight into the database ------------------------------------------------


def _set(**values: object) -> dict[str, object]:
    """The given column values, leaving out those that are None so the database default holds."""
    return {name: value for name, value in values.items() if value is not None}


def add_case(session: Session, status: str = "in_progress", **fields: Any) -> str:
    """`seed_case` with the id as a string, as the API answers it."""
    return str(seed_case(session, status=status, **fields))


def company_case(
    session: Session,
    *,
    status: str = "in_progress",
    thread_key: str | None = None,
    source: str = "folder",
    company: str = "Marbleton Deli Corp",
) -> str:
    """`add_case` of a case with a company name, `Marbleton Deli Corp` unless given."""
    return add_case(
        session, status=status, thread_key=thread_key, source=source, company_name=company
    )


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


# --- reading the database ------------------------------------------------------------------

COUNTED_TABLES = (
    InboundItemRecord,
    InboundAttachment,
    Case,
    CaseThread,
    CaseFlag,
    Document,
    Event,
    Outbox,
)


def counts(session: Session) -> dict[str, int]:
    """Rows of every table a call may write; equal before and after means nothing was written."""
    session.expire_all()
    return {
        t.__tablename__: session.execute(select(func.count()).select_from(t)).scalar_one()
        for t in COUNTED_TABLES
    }


def stored(client: TestClient, item_id: uuid.UUID) -> dict[str, Any]:
    """`GET /inbound/{item_id}`: the stored email as the API answers it."""
    response = client.get(f"/inbound/{item_id}")
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


def count(session: Session, model: type[Any]) -> int:
    """How many rows `model`'s table holds."""
    number: int = session.execute(select(func.count()).select_from(model)).scalar_one()
    return number


def decisions(session: Session) -> dict[str, tuple[str | None, str | None, uuid.UUID | None]]:
    """Decision kind, classification and case of every stored email, by its external id."""
    found = session.execute(
        select(
            InboundItemRecord.external_id,
            InboundItemRecord.decision,
            InboundItemRecord.classification,
            InboundItemRecord.case_id,
        )
    )
    return {external_id: (kind, label, case_id) for external_id, kind, label, case_id in found}


def backend_pid(session: Session) -> int:
    """The PostgreSQL backend process of the session's connection."""
    pid: int = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
    return pid


def wait_until_blocked_by(
    engine: Engine, blocker_pid: int, waiter_pids: list[int], *, what: str
) -> None:
    """Return once the waiter's backend waits for a lock held by the blocker's backend.

    After 10 seconds the test fails with "`what` never waited ...".
    """
    deadline = time.monotonic() + 10
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            if waiter_pids:
                blocked = conn.execute(
                    text("SELECT :blocker = ANY(pg_blocking_pids(:waiter))"),
                    {"blocker": blocker_pid, "waiter": waiter_pids[0]},
                ).scalar_one()
                conn.rollback()
                if blocked:
                    return
            time.sleep(0.02)
    pytest.fail(f"{what} never waited for the lock")


# --- files, emails and the API client --------------------------------------------------------


def sha256(data: bytes) -> str:
    """The hex sha256 of `data`."""
    return hashlib.sha256(data).hexdigest()


def blob_path(root: Path, sha: str) -> Path:
    """Where the contract stores a file: `ab/cd/<sha256>` under the blob directory."""
    return root / sha[:2] / sha[2:4] / sha


def parse(tmp_path: Path, raw: bytes, name: str = "m.eml") -> InboundItem:
    """`raw` written to `tmp_path / name` and read back by `parse_eml`."""
    path = tmp_path / name
    path.write_bytes(raw)
    return parse_eml(path, source="folder")


def fixture_email(name: str) -> InboundItem:
    """An exam email (`case_NN/file.eml` under `FIXTURES`) as the folder source reads it."""
    return parse_eml(FIXTURES / name, source="folder")


def exam_folder(tmp_path: Path) -> Path:
    """A folder `inbox` with the exam emails of a submission, a reply and an auto-reply."""
    folder = tmp_path / "inbox"
    folder.mkdir()
    for name in (
        "case_01/01_submission.eml",
        "case_02/01_reply_with_statement.eml",
        "case_08/01_auto_reply.eml",
    ):
        (folder / name.replace("/", "_")).write_bytes((FIXTURES / name).read_bytes())
    return folder


def mime_attachments(count: int) -> bytes:
    """A `multipart/mixed` entity of `count` one-byte PDF attachments `f0.pdf`, `f1.pdf`, ..."""
    parts = b"".join(
        b"--zz\r\nContent-Type: application/pdf\r\n"
        b"Content-Disposition: attachment; filename=f%d.pdf\r\n\r\nx\r\n" % n
        for n in range(count)
    )
    return b"Content-Type: multipart/mixed; boundary=zz\r\n\r\n" + parts + b"--zz--\r\n"


def fits_contract(item: InboundItem) -> None:
    """Raise `ValidationError` when `POST /inbound` would answer 422."""
    InboundIn.model_validate(inbound_payload(item))


def mock_api(
    handler: Callable[[httpx.Request], httpx.Response], *, api_key: SecretStr | None = None
) -> IntakeApiClient:
    """An API client whose requests `handler` answers instead of a server."""
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test")
    return IntakeApiClient(http, api_key=api_key)


def network_error(request: httpx.Request) -> httpx.Response:
    """A `MockTransport` handler whose connection is refused."""
    raise httpx.ConnectError("connection refused", request=request)


def timeout(request: httpx.Request) -> httpx.Response:
    """A `MockTransport` handler whose read times out."""
    raise httpx.ReadTimeout("timed out", request=request)


def status_answer(code: int, detail: str = "refused") -> Callable[[httpx.Request], httpx.Response]:
    """A `MockTransport` handler that answers `code` with `detail`."""
    return lambda request: httpx.Response(code, json={"detail": detail})


# --- scripts ---------------------------------------------------------------------------------


def load_script(name: str) -> ModuleType:
    """The module `scripts/<name>.py`, loaded under `name`."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
