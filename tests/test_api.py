"""The /health endpoint."""

from collections.abc import Iterator
from typing import NoReturn

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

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


class UnreachableEngine:
    """Stands in for an Engine whose database refuses connections."""

    def connect(self) -> NoReturn:
        raise OperationalError(
            "SELECT 1", {}, Exception("connection to postgresql://user:secret@db failed")
        )


def test_health_reports_unavailable_database(app: FastAPI) -> None:
    app.dependency_overrides[get_engine] = UnreachableEngine
    response = TestClient(app).get("/health")
    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"
    assert "secret" not in response.text
