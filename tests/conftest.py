"""Shared fixtures. Database tests run on a real PostgreSQL, never on the dev database.

TEST_DATABASE_URL names the test database; it is created if missing and wiped before the
run. Without a reachable server the `db` tests are skipped, unless REQUIRE_DB=1 (set in CI),
which turns that into a failure.
"""

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from factories import bearer, blob_settings
from mca_intake.adapters.intake_api import IntakeApiClient
from mca_intake.api.app import create_app
from mca_intake.api.deps import get_session
from mca_intake.config import DEFAULT_DATABASE_URL, get_settings
from mca_intake.domain import Role

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEST_DATABASE_URL = DEFAULT_DATABASE_URL.rsplit("/", 1)[0] + "/mca_intake_test"
DATABASE_SELECTING_OPTIONS = {"dbname", "database", "service", "options"}


def _test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)
    parsed = make_url(url)
    if not parsed.database or not parsed.database.endswith("_test"):
        raise pytest.UsageError("TEST_DATABASE_URL must name a database ending in _test")
    # libpq query options such as ?dbname=... would silently pick another database.
    if DATABASE_SELECTING_OPTIONS & {key.lower() for key in parsed.query}:
        raise pytest.UsageError("TEST_DATABASE_URL must not choose the database in its query")
    return url


def _ensure_database(url: str) -> None:
    """Create the test database through the server's `postgres` database if it is missing."""
    target = make_url(url)
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": target.database},
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def database_url() -> str:
    url = _test_database_url()
    try:
        _ensure_database(url)
    except OperationalError as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__}); run `make db` first")
    return url


@pytest.fixture(scope="session")
def alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


@pytest.fixture(scope="session")
def clean_engine(database_url: str) -> Iterator[Engine]:
    """Engine on an empty test database: the public schema is dropped and recreated."""
    engine = create_engine(database_url)
    with engine.begin() as conn:
        current = conn.execute(text("SELECT current_database()")).scalar_one()
        if not current.endswith("_test"):
            raise pytest.UsageError(f"refusing to wipe database {current!r}: not a _test database")
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def migrated_engine(clean_engine: Engine, alembic_config: Config) -> Engine:
    """Engine on the test database with every migration applied."""
    command.upgrade(alembic_config, "head")
    return clean_engine


@pytest.fixture
def db_conn(migrated_engine: Engine) -> Iterator[Connection]:
    """A connection whose transaction is rolled back after the test."""
    with migrated_engine.connect() as conn:
        trans = conn.begin()
        yield conn
        trans.rollback()


@pytest.fixture
def session(db_conn: Connection) -> Iterator[Session]:
    """A session inside the test's transaction: its commits only release a savepoint."""
    with Session(bind=db_conn, join_transaction_mode="create_savepoint") as s:
        yield s


@pytest.fixture
def blob_dir(tmp_path: Path) -> Path:
    """The test's own blob directory, empty: the API of `api_app` stores files here."""
    path = tmp_path / "blobs"
    path.mkdir()
    return path


@pytest.fixture(scope="session")
def session_blob_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A blob directory shared by the tests of a run, for tests that cannot take `tmp_path`."""
    return tmp_path_factory.mktemp("session-blobs")


@pytest.fixture
def api_app(session: Session, blob_dir: Path) -> Iterator[FastAPI]:
    """The API on the test's session, with the known role keys of `factories.API_KEYS`.

    Its files go to the test's `blob_dir`.
    """
    app = create_app()
    settings = blob_settings(blob_dir)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_settings] = lambda: settings
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
def client_as(api_app: FastAPI) -> Callable[[Role], TestClient]:
    """Builds an API client that sends the key of the given role with every request."""

    def build(role: Role) -> TestClient:
        return TestClient(api_app, headers=bearer(role))

    return build


@pytest.fixture
def client(client_as: Callable[[Role], TestClient]) -> TestClient:
    """An API client with the human key, whose requests use the test's session.

    A request made on behalf of another role passes `headers=bearer(role)`.
    """
    return client_as(Role.HUMAN)


@pytest.fixture
def filter_client(client_as: Callable[[Role], TestClient]) -> TestClient:
    """The test client the filter calls the API through: it sends the filter's key."""
    return client_as(Role.FILTER)


@pytest.fixture
def requests(filter_client: TestClient) -> list[httpx.Request]:
    """Every request sent through `filter_client`, in order."""
    sent: list[httpx.Request] = []
    filter_client.event_hooks = {"request": [sent.append], "response": []}
    return sent


@pytest.fixture
def api(filter_client: TestClient, requests: list[httpx.Request]) -> IntakeApiClient:
    """The filter's client of the API on the test's session; `requests` records its calls."""
    return IntakeApiClient(filter_client)
