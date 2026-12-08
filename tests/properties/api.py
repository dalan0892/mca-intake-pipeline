"""The real API on one rolled-back transaction, for property tests that need the database.

Hypothesis runs many examples in one test, so each example opens its own connection and
transaction here instead of using the function-scoped `client` fixture.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from factories import bearer, blob_settings
from mca_intake.api.app import create_app
from mca_intake.api.deps import get_session
from mca_intake.config import get_settings
from mca_intake.domain import Role


@contextmanager
def api_on_rollback(
    engine: Engine, role: Role = Role.HUMAN, blob_dir: Path | None = None
) -> Iterator[tuple[Session, TestClient]]:
    """A session and an API client on one transaction that is rolled back afterwards.

    The client sends the key of `role`; a request may pass `headers=bearer(...)` for another.
    Files the API stores go to `blob_dir`.
    """
    settings = blob_settings(blob_dir)
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
                app = create_app()
                app.dependency_overrides[get_session] = lambda: session
                app.dependency_overrides[get_settings] = lambda: settings
                yield session, TestClient(app, raise_server_exceptions=False, headers=bearer(role))
        finally:
            trans.rollback()
