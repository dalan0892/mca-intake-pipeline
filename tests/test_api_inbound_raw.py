"""Implementer's unit tests of `raw_sha256` on `POST /inbound` and `GET /inbound/{id}`."""

import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from factories import bearer
from mca_intake.domain import Role

pytestmark = pytest.mark.db

RAW = b"From: a@x\r\nSubject: raw\r\n\r\nbody\r\n"
SHA = hashlib.sha256(RAW).hexdigest()


def email(**extra: object) -> dict[str, object]:
    return {
        "source": "folder",
        "external_id": "<raw@x>",
        "message_id": "<raw@x>",
        "sender": "a@x",
        "received_at": "2026-12-01T15:00:00+00:00",
        **extra,
    }


def test_raw_sha256_is_stored_and_read_back(client: TestClient) -> None:
    # The API stores a raw_sha256 only when its file is in the store.
    uploaded = client.put(f"/blobs/{SHA}", content=RAW, headers=bearer(Role.FILTER))
    assert uploaded.status_code == 201
    stored = client.post("/inbound", json=email(raw_sha256=SHA), headers=bearer(Role.FILTER))

    answer = client.get(f"/inbound/{stored.json()['id']}")

    assert answer.json()["raw_sha256"] == SHA


def test_an_email_without_raw_has_null_raw_sha256(client: TestClient) -> None:
    stored = client.post("/inbound", json=email(), headers=bearer(Role.FILTER))

    assert client.get(f"/inbound/{stored.json()['id']}").json()["raw_sha256"] is None


@pytest.mark.parametrize("bad", ["AB" * 32, "ab", "zz" * 32])
def test_a_raw_sha256_that_is_not_hex_is_422(client: TestClient, bad: str) -> None:
    answer = client.post("/inbound", json=email(raw_sha256=bad), headers=bearer(Role.FILTER))
    assert answer.status_code == 422


def test_the_database_refuses_a_raw_sha256_that_is_not_hex(session: Session) -> None:
    with pytest.raises(IntegrityError, match="ck_inbound_items_raw_sha256_hex"):
        session.execute(
            text(
                "INSERT INTO inbound_items (id, source, external_id, sender, received_at,"
                " raw_sha256) VALUES (gen_random_uuid(), 'folder', 'x', 'a@x', now(), 'nothex')"
            )
        )
