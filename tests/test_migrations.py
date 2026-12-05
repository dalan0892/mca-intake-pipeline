"""Migrations apply to an empty database and match the models."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Engine, inspect

from mca_intake.db.models import Base

pytestmark = pytest.mark.db

TABLES = {"cases", "documents", "events", "inbound_items", "outbox", "steps"}


def test_upgrade_creates_all_tables(migrated_engine: Engine) -> None:
    assert set(inspect(migrated_engine).get_table_names()) >= TABLES


def test_models_match_migrations(migrated_engine: Engine) -> None:
    """Fails when a model changed without a migration: run `make migration name=...`."""
    with migrated_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_server_default": True})
        diff = compare_metadata(context, Base.metadata)
    assert diff == []


def test_check_constraints_match_migrations(migrated_engine: Engine) -> None:
    """Autogenerate ignores CHECK constraints, so compare their names table by table."""
    inspector = inspect(migrated_engine)
    for table in Base.metadata.sorted_tables:
        expected = {c.name for c in table.constraints if isinstance(c, CheckConstraint) and c.name}
        actual = {c["name"] for c in inspector.get_check_constraints(table.name)}
        assert actual == expected, table.name


def test_single_head(alembic_config: Config) -> None:
    assert len(ScriptDirectory.from_config(alembic_config).get_heads()) == 1


def test_downgrade_and_upgrade_round_trip(migrated_engine: Engine, alembic_config: Config) -> None:
    command.downgrade(alembic_config, "base")
    assert set(inspect(migrated_engine).get_table_names()) <= {"alembic_version"}
    command.upgrade(alembic_config, "head")
    assert set(inspect(migrated_engine).get_table_names()) >= TABLES
