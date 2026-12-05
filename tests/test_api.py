"""The /health endpoint."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine

from mca_intake.api.app import create_app
from mca_intake.db.session import get_engine


@pytest.fixture
def app() -> Iterator[FastAPI]:
    app = create_app()
    yield app
    app.dependency_overrides.clear()


@pytest.mark.db
def test_health_ok(app: FastAPI, migrated_engine: Engine) -> None:
    app.dependency_overrides[get_engine] = lambda: migrated_engine
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["database"] == "ok"


def test_health_reports_unavailable_database(app: FastAPI) -> None:
    # Nothing listens on port 1, so the connection is refused at once.
    engine = create_engine("postgresql+psycopg://user:secret@127.0.0.1:1/none")
    app.dependency_overrides[get_engine] = lambda: engine
    response = TestClient(app).get("/health")
    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"
    assert "secret" not in response.text
