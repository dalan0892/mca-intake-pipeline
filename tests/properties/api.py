"""The real API on one rolled-back transaction, for property tests that need the database.

Hypothesis runs many examples in one test, so each example opens its own connection and
transaction here instead of using the function-scoped `client` fixture.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from mca_intake.api.app import create_app
from mca_intake.api.deps import get_session


@contextmanager
def api_on_rollback(engine: Engine) -> Iterator[tuple[Session, TestClient]]:
    """A session and an API client on one transaction that is rolled back afterwards."""
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
                app = create_app()
                app.dependency_overrides[get_session] = lambda: session
                yield session, TestClient(app, raise_server_exceptions=False)
        finally:
            trans.rollback()
