"""Implementer's unit tests of `PUT /blobs/{sha256}` and `GET /blobs/{sha256}`."""

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from factories import api_settings
from mca_intake.api.deps import get_blob_store
from mca_intake.config import Settings, get_settings
from mca_intake.db.models import Event
from mca_intake.domain import Role
from mca_intake.errors import StorageUnavailable
from mca_intake.services.blobs import BlobStore

pytestmark = pytest.mark.db

LIMIT = 64
DATA = b"%PDF-1.7 synthetic statement"
SHA = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def root(api_app: FastAPI, tmp_path: Path) -> Path:
    """The storage folder of the test, with a size limit of `LIMIT` bytes."""

    def settings() -> Settings:
        return api_settings().model_copy(
            update={"blob_dir": tmp_path / "blobs", "blob_max_bytes": LIMIT}
        )

    api_app.dependency_overrides[get_settings] = settings
    return tmp_path / "blobs"


@pytest.fixture
def as_role(client_as: Callable[[Role], TestClient], root: Path) -> Callable[[Role], TestClient]:
    return client_as


def test_put_stores_a_new_file_with_201_then_200(
    as_role: Callable[[Role], TestClient], root: Path
) -> None:
    filter_client = as_role(Role.FILTER)

    first = filter_client.put(f"/blobs/{SHA}", content=DATA)
    again = filter_client.put(f"/blobs/{SHA}", content=DATA)

    assert (first.status_code, first.json()) == (201, {"sha256": SHA, "created": True})
    assert (again.status_code, again.json()) == (200, {"sha256": SHA, "created": False})
    assert (root / SHA[:2] / SHA[2:4] / SHA).read_bytes() == DATA


def test_put_with_another_hash_is_422_without_content(
    as_role: Callable[[Role], TestClient], root: Path
) -> None:
    answer = as_role(Role.FILTER).put(f"/blobs/{'0' * 64}", content=DATA)

    assert answer.status_code == 422
    assert DATA.decode() not in answer.text
    assert not root.exists() or not any(root.rglob("*"))


@pytest.mark.parametrize("path", ["abc", SHA.upper(), SHA + "0"])
def test_put_with_a_path_that_is_not_a_sha256_is_422(
    as_role: Callable[[Role], TestClient], path: str
) -> None:
    assert as_role(Role.FILTER).put(f"/blobs/{path}", content=DATA).status_code == 422


def test_put_over_the_limit_by_content_length_is_413(
    as_role: Callable[[Role], TestClient],
) -> None:
    big = b"x" * (LIMIT + 1)

    answer = as_role(Role.FILTER).put(f"/blobs/{hashlib.sha256(big).hexdigest()}", content=big)

    assert answer.status_code == 413


def test_put_over_the_limit_without_content_length_is_413(
    as_role: Callable[[Role], TestClient],
) -> None:
    big = b"x" * (LIMIT + 1)

    def chunks() -> Iterator[bytes]:
        yield big[:40]
        yield big[40:]

    answer = as_role(Role.FILTER).put(f"/blobs/{hashlib.sha256(big).hexdigest()}", content=chunks())

    assert answer.status_code == 413


def test_put_at_the_limit_is_stored(as_role: Callable[[Role], TestClient]) -> None:
    exact = b"x" * LIMIT

    answer = as_role(Role.FILTER).put(f"/blobs/{hashlib.sha256(exact).hexdigest()}", content=exact)

    assert answer.status_code == 201


@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
def test_only_the_filter_may_put(as_role: Callable[[Role], TestClient], role: Role) -> None:
    assert as_role(role).put(f"/blobs/{SHA}", content=DATA).status_code == 403


def test_put_without_a_key_is_401(api_app: FastAPI, root: Path) -> None:
    assert TestClient(api_app).put(f"/blobs/{SHA}", content=DATA).status_code == 401


@pytest.mark.parametrize("role", [Role.AGENT, Role.HUMAN])
def test_get_returns_the_bytes(as_role: Callable[[Role], TestClient], role: Role) -> None:
    as_role(Role.FILTER).put(f"/blobs/{SHA}", content=DATA)

    answer = as_role(role).get(f"/blobs/{SHA}")

    assert answer.status_code == 200
    assert answer.content == DATA
    assert answer.headers["content-type"] == "application/octet-stream"


def test_get_of_an_unknown_file_is_404(as_role: Callable[[Role], TestClient]) -> None:
    assert as_role(Role.AGENT).get(f"/blobs/{SHA}").status_code == 404


def test_the_filter_may_not_get(as_role: Callable[[Role], TestClient]) -> None:
    assert as_role(Role.FILTER).get(f"/blobs/{SHA}").status_code == 403


def test_a_disk_error_is_503(api_app: FastAPI, as_role: Callable[[Role], TestClient]) -> None:
    class BrokenStore(BlobStore):
        def put(self, sha256: str, data: bytes) -> bool:
            raise StorageUnavailable(f"cannot write blob {sha256}: OSError")

    api_app.dependency_overrides[get_blob_store] = lambda: BrokenStore(Path("unused"))

    answer = as_role(Role.FILTER).put(f"/blobs/{SHA}", content=DATA)

    assert answer.status_code == 503
    assert answer.json() == {"detail": f"cannot write blob {SHA}: OSError"}


def test_uploading_writes_no_event(as_role: Callable[[Role], TestClient], session: Session) -> None:
    before = session.scalar(select(func.count()).select_from(Event))

    as_role(Role.FILTER).put(f"/blobs/{SHA}", content=DATA)

    assert session.scalar(select(func.count()).select_from(Event)) == before
