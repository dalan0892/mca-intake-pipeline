"""Implementer's unit tests of `raw_sha256` on `POST /inbound` and `GET /inbound/{id}`."""

import hashlib
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from factories import bearer
from mca_intake.api.deps import get_blob_store
from mca_intake.db.models import Event, InboundItemRecord
from mca_intake.domain import Role
from mca_intake.errors import StorageUnavailable, ValidationFailed
from mca_intake.services.blobs import BlobStore
from mca_intake.services.inbound import InboundIn, store_inbound

pytestmark = pytest.mark.db

RAW = b"From: a@x\r\nSubject: raw\r\n\r\nbody\r\n"
SHA = hashlib.sha256(RAW).hexdigest()
MISSING = "cd" * 32


@pytest.fixture
def raw_stored(blob_dir: Path) -> str:
    """The raw email `RAW` is in the API's file storage; its sha256."""
    BlobStore(blob_dir).put(SHA, RAW)
    return SHA


def stored_counts(session: Session) -> tuple[int, int]:
    """How many inbound emails and events are stored."""
    emails = session.scalar(select(func.count()).select_from(InboundItemRecord))
    events = session.scalar(select(func.count()).select_from(Event))
    return emails or 0, events or 0


def raw_body(**extra: object) -> dict[str, object]:
    return {
        "source": "folder",
        "external_id": "<raw@x>",
        "message_id": "<raw@x>",
        "sender": "a@x",
        "received_at": "2026-12-01T15:00:00+00:00",
        **extra,
    }


def test_raw_sha256_is_stored_and_read_back(client: TestClient, raw_stored: str) -> None:
    stored = client.post(
        "/inbound", json=raw_body(raw_sha256=raw_stored), headers=bearer(Role.FILTER)
    )
    assert stored.status_code == 201

    answer = client.get(f"/inbound/{stored.json()['id']}")

    assert answer.json()["raw_sha256"] == raw_stored


def test_a_raw_sha256_whose_file_is_not_stored_is_422_and_writes_nothing(
    client: TestClient, session: Session
) -> None:
    before = stored_counts(session)

    answer = client.post("/inbound", json=raw_body(raw_sha256=MISSING), headers=bearer(Role.FILTER))

    assert answer.status_code == 422
    assert answer.json() == {"detail": f"raw email file {MISSING} is not stored"}
    assert stored_counts(session) == before


def test_a_duplicate_whose_raw_file_is_not_stored_is_422(
    client: TestClient, raw_stored: str
) -> None:
    first = client.post(
        "/inbound", json=raw_body(raw_sha256=raw_stored), headers=bearer(Role.FILTER)
    )
    assert first.status_code == 201

    again = client.post("/inbound", json=raw_body(raw_sha256=MISSING), headers=bearer(Role.FILTER))

    assert again.status_code == 422


def test_a_stored_duplicate_with_its_file_is_200(client: TestClient, raw_stored: str) -> None:
    body = raw_body(raw_sha256=raw_stored)
    first = client.post("/inbound", json=body, headers=bearer(Role.FILTER))

    again = client.post("/inbound", json=body, headers=bearer(Role.FILTER))

    assert (again.status_code, again.json()) == (200, {"id": first.json()["id"], "duplicate": True})


def test_a_disk_error_while_checking_the_raw_file_is_503(
    api_app: FastAPI, client: TestClient, session: Session
) -> None:
    class BrokenStore(BlobStore):
        def exists(self, sha256: str) -> bool:
            raise StorageUnavailable(f"cannot check blob {sha256}: OSError")

    api_app.dependency_overrides[get_blob_store] = lambda: BrokenStore(Path("unused"))
    before = stored_counts(session)

    answer = client.post("/inbound", json=raw_body(raw_sha256=SHA), headers=bearer(Role.FILTER))

    assert answer.status_code == 503
    assert answer.json() == {"detail": f"cannot check blob {SHA}: OSError"}
    assert stored_counts(session) == before


def test_attachment_files_are_not_checked(client: TestClient) -> None:
    attachment = {
        "filename": "a.pdf",
        "content_type": "application/pdf",
        "size": 1,
        "sha256": MISSING,
    }

    answer = client.post(
        "/inbound", json=raw_body(attachments=[attachment]), headers=bearer(Role.FILTER)
    )

    assert answer.status_code == 201


def test_an_email_without_raw_has_null_raw_sha256(client: TestClient) -> None:
    stored = client.post("/inbound", json=raw_body(), headers=bearer(Role.FILTER))

    assert client.get(f"/inbound/{stored.json()['id']}").json()["raw_sha256"] is None


@pytest.mark.parametrize("bad", ["AB" * 32, "ab", "zz" * 32])
def test_a_raw_sha256_that_is_not_hex_is_422(client: TestClient, bad: str) -> None:
    answer = client.post("/inbound", json=raw_body(raw_sha256=bad), headers=bearer(Role.FILTER))
    assert answer.status_code == 422


def test_the_service_without_a_file_storage_refuses_a_raw_sha256(session: Session) -> None:
    email_in = InboundIn.model_validate(raw_body(raw_sha256=SHA))
    before = stored_counts(session)

    with pytest.raises(ValidationFailed, match=f"raw email file {SHA} is not stored"):
        store_inbound(session, email_in)

    assert stored_counts(session) == before


def test_the_database_refuses_a_raw_sha256_that_is_not_hex(session: Session) -> None:
    with pytest.raises(IntegrityError, match="ck_inbound_items_raw_sha256_hex"):
        session.execute(
            text(
                "INSERT INTO inbound_items (id, source, external_id, sender, received_at,"
                " raw_sha256) VALUES (gen_random_uuid(), 'folder', 'x', 'a@x', now(), 'nothex')"
            )
        )
