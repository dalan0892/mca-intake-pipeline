"""Acceptance tests: `POST /inbound` checks that the raw email's file is stored.

Each test names the rule of the step's contract it checks (rule10-rule13) in its name.
Everything runs on the real app over the test database (`api_app`), with the test's own blob
directory (`blob_dir`). A file is put in the store either through `PUT /blobs` with the
filter's key or by writing it straight to `blob_dir/ab/cd/<sha256>`. A disk read error is made
by taking every permission away from a folder of the store. Only the raw email's file is
checked in this step: attachments are posted without files throughout.
"""

import hashlib
import os
import stat
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from factories import API_KEYS, FIXTURES, ListSource, attachment, bearer, seed_email
from factories import email as inbound_body
from mca_intake.adapters.base import Attachment, InboundItem
from mca_intake.adapters.folder import FolderSource
from mca_intake.adapters.intake_api import ApiUnavailable, IntakeApiClient
from mca_intake.core.filter import run_filter
from mca_intake.db.models import Event, InboundAttachment, InboundItemRecord
from mca_intake.domain import Role

pytestmark = pytest.mark.db

SECRET = "SECRET-RAW-CHECK-7f3a"
RAW = f"From: someone@x.example\r\nSubject: {SECRET}\r\n\r\nbody {SECRET}\r\n".encode()
PDF = b"%PDF-1.4 attached statement"
RECEIVED = datetime(2026, 12, 1, 15, tzinfo=UTC)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob_path(root: Path, sha: str) -> Path:
    return root / sha[:2] / sha[2:4] / sha


def place(root: Path, data: bytes) -> str:
    """Write `data` straight into the store, as the API keeps it, and return its hash."""
    sha = sha256(data)
    target = blob_path(root, sha)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return sha


def body(**fields: Any) -> dict[str, Any]:
    """An inbound email whose text carries the secret marker, with one attachment."""
    defaults: dict[str, Any] = {
        "subject": f"Application {SECRET}",
        "body": f"Statements attached. {SECRET}",
        "attachments": [attachment("statement.pdf", sha256(PDF), size=len(PDF))],
    }
    defaults.update(fields)
    return inbound_body(**defaults)


def counts(session: Session) -> dict[str, int]:
    tables = {"items": InboundItemRecord, "attachments": InboundAttachment, "events": Event}
    return {
        name: session.scalar(select(func.count()).select_from(table)) or 0
        for name, table in tables.items()
    }


def row_state(session: Session, item_id: uuid.UUID | str) -> dict[str, Any]:
    """Every column of a stored email, its attachments and its events, read fresh."""
    session.expire_all()
    record = session.get(InboundItemRecord, uuid.UUID(str(item_id)))
    assert record is not None
    columns = {c.key: getattr(record, c.key) for c in InboundItemRecord.__table__.columns}
    files = session.scalars(
        select(InboundAttachment.sha256).where(InboundAttachment.inbound_item_id == record.id)
    ).all()
    return {"columns": columns, "attachments": list(files)}


def assert_no_leak(response: httpx.Response, *forbidden: str) -> None:
    for text in (SECRET, *forbidden):
        assert text not in response.text, text


@pytest.fixture
def filter_client(api_app: FastAPI) -> TestClient:
    return TestClient(api_app, headers=bearer(Role.FILTER), raise_server_exceptions=False)


@pytest.fixture
def human_client(api_app: FastAPI) -> TestClient:
    return TestClient(api_app, headers=bearer(Role.HUMAN), raise_server_exceptions=False)


@pytest.fixture
def clients(filter_client: TestClient, human_client: TestClient) -> dict[Role, TestClient]:
    return {Role.FILTER: filter_client, Role.HUMAN: human_client}


@pytest.fixture
def lock() -> Iterator[Callable[[Path], None]]:
    """Takes every permission away from a folder; they are given back after the test."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads any folder, so permissions cannot make a read fail")
    locked: list[Path] = []

    def take(folder: Path) -> None:
        folder.chmod(0)
        locked.append(folder)

    yield take
    for folder in reversed(locked):
        folder.chmod(stat.S_IRWXU)


# --- rule 10: a raw_sha256 without its file is 422 and writes nothing ------------------------


@pytest.mark.parametrize("role", [Role.FILTER, Role.HUMAN])
def test_rule10_raw_sha256_without_its_file_is_422_and_writes_nothing(
    clients: dict[Role, TestClient], session: Session, role: Role
) -> None:
    sent = body(raw_sha256=sha256(RAW))
    before = counts(session)

    response = clients[role].post("/inbound", json=sent)

    assert response.status_code == 422, response.text
    assert counts(session) == before
    stored = session.scalar(
        select(func.count())
        .select_from(InboundItemRecord)
        .where(InboundItemRecord.message_id == sent["message_id"])
    )
    assert stored == 0


def test_rule10_raw_missing_in_an_empty_store_is_422(
    filter_client: TestClient, session: Session, blob_dir: Path
) -> None:
    assert list(blob_dir.iterdir()) == []
    before = counts(session)

    response = filter_client.post("/inbound", json=body(raw_sha256=sha256(RAW)))

    assert response.status_code == 422, response.text
    assert counts(session) == before


def test_rule10_stored_attachment_file_does_not_stand_in_for_the_raw_email(
    filter_client: TestClient, session: Session, blob_dir: Path
) -> None:
    place(blob_dir, PDF)
    other = place(blob_dir, b"another email entirely")
    before = counts(session)

    response = filter_client.post("/inbound", json=body(raw_sha256=sha256(RAW)))

    assert response.status_code == 422, response.text
    assert counts(session) == before
    assert other != sha256(RAW)


def test_rule10_error_detail_names_neither_the_blob_folder_nor_the_content(
    filter_client: TestClient, blob_dir: Path, tmp_path: Path
) -> None:
    sha = sha256(RAW)

    response = filter_client.post("/inbound", json=body(raw_sha256=sha))

    assert response.status_code == 422, response.text
    assert_no_leak(
        response,
        str(blob_dir),
        str(tmp_path),
        blob_dir.name + "/",
        f"{sha[:2]}/{sha[2:4]}",
        "Statements attached",
    )


def test_rule10_nothing_is_written_even_when_later_retried_with_the_file(
    filter_client: TestClient, session: Session, blob_dir: Path
) -> None:
    sent = body(raw_sha256=sha256(RAW))
    assert filter_client.post("/inbound", json=sent).status_code == 422
    before = counts(session)

    place(blob_dir, RAW)
    again = filter_client.post("/inbound", json=sent)

    assert again.status_code == 201, again.text
    assert again.json()["duplicate"] is False
    assert counts(session) == {
        "items": before["items"] + 1,
        "attachments": before["attachments"] + 1,
        "events": before["events"] + 1,
    }


# --- rule 11: with the file stored, or without raw_sha256, as before -----------------------


def test_rule11_raw_uploaded_through_put_blobs_is_201_and_stored(
    filter_client: TestClient, client: TestClient, session: Session
) -> None:
    sha = sha256(RAW)
    upload = filter_client.put(
        f"/blobs/{sha}", content=RAW, headers={"Content-Type": "application/octet-stream"}
    )
    assert upload.status_code == 201, upload.text
    before = counts(session)

    response = filter_client.post("/inbound", json=body(raw_sha256=sha))

    assert response.status_code == 201, response.text
    assert response.json()["duplicate"] is False
    one = client.get(f"/inbound/{response.json()['id']}").json()
    assert one["raw_sha256"] == sha
    assert [a["sha256"] for a in one["attachments"]] == [sha256(PDF)]
    assert counts(session) == {
        "items": before["items"] + 1,
        "attachments": before["attachments"] + 1,
        "events": before["events"] + 1,
    }


@pytest.mark.parametrize("role", [Role.FILTER, Role.HUMAN])
def test_rule11_raw_placed_in_the_store_is_201(
    clients: dict[Role, TestClient], session: Session, blob_dir: Path, role: Role
) -> None:
    sha = place(blob_dir, RAW)

    response = clients[role].post("/inbound", json=body(raw_sha256=sha))

    assert response.status_code == 201, response.text
    assert row_state(session, response.json()["id"])["columns"]["raw_sha256"] == sha


def test_rule11_attachment_files_are_not_checked(filter_client: TestClient, blob_dir: Path) -> None:
    sha = place(blob_dir, RAW)
    files = [attachment(f"{n}.pdf", sha256(b"never stored %d" % n)) for n in range(3)]

    response = filter_client.post("/inbound", json=body(raw_sha256=sha, attachments=files))

    assert response.status_code == 201, response.text


def test_rule11_repeat_with_the_file_stored_is_200_duplicate_as_before(
    filter_client: TestClient, session: Session, blob_dir: Path
) -> None:
    sent = body(raw_sha256=place(blob_dir, RAW))
    first = filter_client.post("/inbound", json=sent)
    assert first.status_code == 201, first.text
    before = counts(session)

    again = filter_client.post("/inbound", json=sent)

    assert again.status_code == 200, again.text
    assert again.json() == {"id": first.json()["id"], "duplicate": True}
    assert counts(session) == before


@pytest.mark.parametrize("role", [Role.FILTER, Role.HUMAN])
def test_rule11_without_raw_sha256_is_201_with_an_empty_store(
    clients: dict[Role, TestClient], session: Session, blob_dir: Path, role: Role
) -> None:
    before = counts(session)

    response = clients[role].post("/inbound", json=body())

    assert response.status_code == 201, response.text
    assert row_state(session, response.json()["id"])["columns"]["raw_sha256"] is None
    assert counts(session)["items"] == before["items"] + 1
    assert list(blob_dir.iterdir()) == []


def test_rule11_without_raw_sha256_never_reads_the_disk(
    filter_client: TestClient, blob_dir: Path, lock: Callable[[Path], None]
) -> None:
    lock(blob_dir)

    response = filter_client.post("/inbound", json=body())

    assert response.status_code == 201, response.text


def test_rule11_bad_raw_sha256_is_still_422_from_the_contract(
    filter_client: TestClient, session: Session
) -> None:
    before = counts(session)

    response = filter_client.post("/inbound", json=body(raw_sha256="AB" * 32))

    assert response.status_code == 422, response.text
    assert counts(session) == before


# --- rule 12: a duplicate whose file is missing is 422 too ---------------------------------


def test_rule12_repeat_after_its_file_is_gone_is_422_and_the_stored_email_unchanged(
    filter_client: TestClient, session: Session, blob_dir: Path
) -> None:
    sha = place(blob_dir, RAW)
    sent = body(raw_sha256=sha)
    first = filter_client.post("/inbound", json=sent)
    assert first.status_code == 201, first.text
    kept = row_state(session, first.json()["id"])
    before = counts(session)
    blob_path(blob_dir, sha).unlink()

    again = filter_client.post("/inbound", json=sent)

    assert again.status_code == 422, again.text
    assert_no_leak(again, str(blob_dir))
    assert counts(session) == before
    assert row_state(session, first.json()["id"]) == kept


def test_rule12_same_message_id_from_another_mailbox_with_a_missing_file_is_422(
    filter_client: TestClient, session: Session, blob_dir: Path
) -> None:
    sent = body(raw_sha256=place(blob_dir, RAW))
    first = filter_client.post("/inbound", json=sent)
    assert first.status_code == 201, first.text
    kept = row_state(session, first.json()["id"])
    before = counts(session)
    copy = {**sent, "external_id": "<other-mailbox@x.example>", "raw_sha256": sha256(b"copy")}

    again = filter_client.post("/inbound", json=copy)

    assert again.status_code == 422, again.text
    assert counts(session) == before
    assert row_state(session, first.json()["id"]) == kept


def test_rule12_duplicate_of_an_email_stored_without_raw_is_422_when_the_file_is_missing(
    filter_client: TestClient, session: Session
) -> None:
    item_id = seed_email(session, subject="seeded")
    kept = row_state(session, item_id)
    message_id = kept["columns"]["message_id"]
    before = counts(session)

    again = filter_client.post(
        "/inbound",
        json=body(external_id=message_id, message_id=message_id, raw_sha256=sha256(RAW)),
    )

    assert again.status_code == 422, again.text
    assert counts(session) == before
    assert row_state(session, item_id) == kept


def test_rule12_duplicate_by_source_and_external_id_with_a_missing_file_is_422(
    filter_client: TestClient, session: Session
) -> None:
    sent = body(message_id=None, external_id="gmail-17f00", attachments=[])
    first = filter_client.post("/inbound", json=sent)
    assert first.status_code == 201, first.text
    kept = row_state(session, first.json()["id"])
    before = counts(session)

    again = filter_client.post("/inbound", json={**sent, "raw_sha256": sha256(RAW)})

    assert again.status_code == 422, again.text
    assert counts(session) == before
    assert row_state(session, first.json()["id"]) == kept


# --- rule 13: a disk read error during the check is 503 ------------------------------------


def test_rule13_unreadable_blob_folder_is_503_and_writes_nothing(
    filter_client: TestClient,
    session: Session,
    blob_dir: Path,
    tmp_path: Path,
    lock: Callable[[Path], None],
) -> None:
    sha = place(blob_dir, RAW)
    lock(blob_dir)
    before = counts(session)

    response = filter_client.post("/inbound", json=body(raw_sha256=sha))

    assert response.status_code == 503, response.text
    assert counts(session) == before
    assert_no_leak(response, str(blob_dir), str(tmp_path), "Statements attached")


def test_rule13_unreadable_folder_holding_the_file_is_503_not_201_or_422(
    filter_client: TestClient, session: Session, blob_dir: Path, lock: Callable[[Path], None]
) -> None:
    sha = place(blob_dir, RAW)
    lock(blob_path(blob_dir, sha).parent)
    before = counts(session)

    response = filter_client.post("/inbound", json=body(raw_sha256=sha))

    assert response.status_code == 503, response.text
    assert counts(session) == before


def test_rule13_read_error_on_a_duplicate_is_503_and_the_stored_email_unchanged(
    filter_client: TestClient, session: Session, blob_dir: Path, lock: Callable[[Path], None]
) -> None:
    sent = body(raw_sha256=place(blob_dir, RAW))
    first = filter_client.post("/inbound", json=sent)
    assert first.status_code == 201, first.text
    kept = row_state(session, first.json()["id"])
    before = counts(session)
    lock(blob_dir)

    again = filter_client.post("/inbound", json=sent)

    assert again.status_code == 503, again.text
    assert counts(session) == before
    assert row_state(session, first.json()["id"]) == kept


# --- the filter end to end ------------------------------------------------------------------


def passing_uploads(target: TestClient) -> IntakeApiClient:
    """A filter client whose uploads are answered 201 without storing anything.

    Every other request goes to the real API, so `POST /inbound` finds no file on disk.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            return httpx.Response(201, json={"sha256": request.url.path[-64:], "created": True})
        headers = {"Authorization": request.headers["Authorization"]}
        if "Content-Type" in request.headers:
            headers["Content-Type"] = request.headers["Content-Type"]
        real = target.request(
            request.method,
            request.url.path,
            params=request.url.params,
            content=request.content or None,
            headers=headers,
        )
        return httpx.Response(real.status_code, content=real.content, headers=real.headers)

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test")
    return IntakeApiClient(http, api_key=SecretStr(API_KEYS[Role.FILTER]))


def mail(raw: bytes) -> InboundItem:
    own_id = f"<{uuid.uuid4()}@check.example>"
    return InboundItem(
        source="folder",
        external_id=own_id,
        sender="someone@x.example",
        received_at=RECEIVED,
        body="hello",
        thread_key=own_id,
        message_id=own_id,
        subject="Application",
        attachments=(Attachment("s.pdf", "application/pdf", PDF),),
        raw=raw,
    )


def exam_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "inbox"
    folder.mkdir()
    for name in (
        "case_01/01_submission.eml",
        "case_02/01_reply_with_statement.eml",
        "case_08/01_auto_reply.eml",
    ):
        (folder / name.replace("/", "_")).write_bytes((FIXTURES / name).read_bytes())
    return folder


def test_rule11_filter_run_uploads_first_so_every_email_is_stored(
    filter_client: TestClient, session: Session, blob_dir: Path, tmp_path: Path
) -> None:
    folder = exam_folder(tmp_path)
    api = IntakeApiClient(filter_client)

    results = run_filter(FolderSource(folder), api)
    after = counts(session)
    again = run_filter(FolderSource(folder), api)

    assert len(results) == 3
    assert all(r.outcome != "rejected" for r in results), results
    assert all(r.inbound_item_id is not None for r in results)
    for result in results:
        sha = row_state(session, str(result.inbound_item_id))["columns"]["raw_sha256"]
        assert blob_path(blob_dir, sha).is_file()
    assert {sha256(p.read_bytes()) for p in folder.iterdir()} == {
        row_state(session, str(r.inbound_item_id))["columns"]["raw_sha256"] for r in results
    }
    assert all(r.outcome != "rejected" for r in again), again
    assert counts(session) == after


def test_rule10_filter_quarantines_an_email_whose_file_never_reached_the_store(
    filter_client: TestClient, session: Session
) -> None:
    lost, kept_raw = b"raw bytes the store never got", b""
    before = counts(session)

    results = run_filter(ListSource(mail(lost), mail(kept_raw)), passing_uploads(filter_client))

    assert [(r.outcome, r.reason) for r in results] == [
        ("rejected", "api_rejected_422"),
        ("agent", ""),
    ]
    assert counts(session)["items"] == before["items"] + 1


def test_rule13_filter_stops_the_run_on_a_disk_read_error_and_stores_nothing(
    filter_client: TestClient,
    session: Session,
    blob_dir: Path,
    lock: Callable[[Path], None],
) -> None:
    lock(blob_dir)
    before = counts(session)

    with pytest.raises(ApiUnavailable):
        run_filter(ListSource(mail(RAW), mail(b"")), passing_uploads(filter_client))

    assert counts(session) == before
