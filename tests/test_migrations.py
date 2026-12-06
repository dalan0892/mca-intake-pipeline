"""Migrations apply to an empty database and match the models."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Connection, Engine, inspect, text

from mca_intake.db.models import Base

pytestmark = pytest.mark.db

TABLES = {
    "cases",
    "case_flags",
    "case_threads",
    "documents",
    "events",
    "inbound_attachments",
    "inbound_items",
    "outbox",
}


def test_upgrade_creates_all_tables(migrated_engine: Engine) -> None:
    assert set(inspect(migrated_engine).get_table_names()) >= TABLES


def test_step_engine_table_is_gone(migrated_engine: Engine) -> None:
    assert "steps" not in inspect(migrated_engine).get_table_names()


def test_models_match_migrations(migrated_engine: Engine) -> None:
    """Fails when a model changed without a migration: run `make migration name=...`."""
    with migrated_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_server_default": True})
        diff = compare_metadata(context, Base.metadata)
    assert diff == []


CONSTRAINT_DEFS = text(
    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
    "WHERE conrelid = CAST(:table AS regclass) AND contype = 'c'"
)


def _check_definitions(conn: Connection, table: str) -> dict[str, str]:
    return {row[0]: row[1] for row in conn.execute(CONSTRAINT_DEFS, {"table": table})}


def test_check_constraints_match_migrations(migrated_engine: Engine) -> None:
    """Autogenerate ignores CHECK constraints, so compare names and definitions directly.

    Each model CHECK is added to an empty copy of its table, so PostgreSQL normalizes both
    sides the same way before `pg_get_constraintdef` output is compared.
    """
    with migrated_engine.connect() as conn, conn.begin() as trans:
        for table in Base.metadata.sorted_tables:
            copy = f"model_{table.name}"
            conn.execute(text(f'CREATE TEMP TABLE "{copy}" (LIKE "{table.name}")'))
            for constraint in table.constraints:
                if isinstance(constraint, CheckConstraint):
                    sql = str(constraint.sqltext.compile(dialect=conn.dialect))
                    conn.execute(
                        text(
                            f'ALTER TABLE "{copy}" ADD CONSTRAINT "{constraint.name}" CHECK ({sql})'
                        )
                    )
            assert _check_definitions(conn, table.name) == _check_definitions(conn, copy), (
                f"CHECK constraints of {table.name} differ from the models: add a migration"
            )
        trans.rollback()


def test_single_head(alembic_config: Config) -> None:
    assert len(ScriptDirectory.from_config(alembic_config).get_heads()) == 1


def test_downgrade_and_upgrade_round_trip(migrated_engine: Engine, alembic_config: Config) -> None:
    command.downgrade(alembic_config, "base")
    assert set(inspect(migrated_engine).get_table_names()) <= {"alembic_version"}
    command.upgrade(alembic_config, "head")
    assert set(inspect(migrated_engine).get_table_names()) >= TABLES


def test_downgrade_refuses_to_drop_recorded_decisions(
    migrated_engine: Engine, alembic_config: Config
) -> None:
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO inbound_items (id, source, external_id, sender, received_at, decision)"
                " VALUES (gen_random_uuid(), 'folder', 'decided', 'm@x', now(), 'noise')"
            )
        )
    try:
        with pytest.raises(RuntimeError, match="recorded decisions"):
            command.downgrade(alembic_config, "3b1f9c2d7a40")
        assert "decision" in {
            c["name"] for c in inspect(migrated_engine).get_columns("inbound_items")
        }
    finally:
        with migrated_engine.begin() as conn:
            conn.execute(text("DELETE FROM inbound_items WHERE external_id = 'decided'"))
