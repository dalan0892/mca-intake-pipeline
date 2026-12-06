"""case threads, case flags, outbox message id, sha256 check; drop steps

Adds case_threads, case_flags, outbox.message_id_header and the documents.sha256 format
check; removes the steps table.

Revision ID: 0703b83ab214
Revises: c205ad1cf969
Create Date: 2026-12-06 16:07:07.355070+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0703b83ab214"
down_revision: str | None = "c205ad1cf969"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "case_threads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("thread_key", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_case_threads_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_case_threads")),
        sa.UniqueConstraint(
            "case_id",
            "source",
            "thread_key",
            name=op.f("uq_case_threads_case_id_source_thread_key"),
        ),
    )
    op.create_index(
        "ix_case_threads_source_thread_key", "case_threads", ["source", "thread_key"], unique=False
    )
    op.create_table(
        "case_flags",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=True),
        sa.Column("inbound_item_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("reason", sa.Text(), server_default="", nullable=False),
        sa.Column("created_by", sa.String(length=10), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.String(length=320), nullable=True),
        sa.CheckConstraint(
            "created_by IN ('filter', 'agent', 'human')", name=op.f("ck_case_flags_created_by")
        ),
        sa.CheckConstraint("kind <> ''", name=op.f("ck_case_flags_kind_not_empty")),
        sa.CheckConstraint("severity IN ('soft', 'hard')", name=op.f("ck_case_flags_severity")),
        sa.CheckConstraint(
            "(resolved_at IS NULL) = (resolved_by IS NULL)",
            name=op.f("ck_case_flags_resolved_with_author"),
        ),
        sa.CheckConstraint(
            "case_id IS NOT NULL OR inbound_item_id IS NOT NULL",
            name=op.f("ck_case_flags_has_subject"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"], ["cases.id"], name=op.f("fk_case_flags_case_id_cases"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["inbound_item_id"],
            ["inbound_items.id"],
            name=op.f("fk_case_flags_inbound_item_id_inbound_items"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_case_flags")),
    )
    op.create_index(op.f("ix_case_flags_case_id"), "case_flags", ["case_id"], unique=False)
    op.create_index(
        op.f("ix_case_flags_inbound_item_id"), "case_flags", ["inbound_item_id"], unique=False
    )
    op.create_index(
        "uq_case_flags_open",
        "case_flags",
        ["case_id", "inbound_item_id", "kind"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index(op.f("ix_steps_case_id"), table_name="steps")
    op.drop_index("ix_steps_status_next_run_at", table_name="steps")
    op.drop_table("steps")
    op.add_column("outbox", sa.Column("message_id_header", sa.String(length=998), nullable=True))
    op.create_unique_constraint(
        op.f("uq_outbox_message_id_header"), "outbox", ["message_id_header"]
    )
    op.create_check_constraint(
        op.f("ck_documents_sha256_hex"), "documents", "sha256 ~ '^[0-9a-f]{64}$'"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_documents_sha256_hex"), "documents", type_="check")
    op.drop_constraint(op.f("uq_outbox_message_id_header"), "outbox", type_="unique")
    op.drop_column("outbox", "message_id_header")
    op.create_table(
        "steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_run_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')", name=op.f("ck_steps_status")
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_steps_attempts_non_negative")),
        sa.ForeignKeyConstraint(
            ["case_id"], ["cases.id"], name=op.f("fk_steps_case_id_cases"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_steps")),
    )
    op.create_index(op.f("ix_steps_case_id"), "steps", ["case_id"], unique=False)
    op.create_index("ix_steps_status_next_run_at", "steps", ["status", "next_run_at"], unique=False)
    op.drop_index(
        "uq_case_flags_open",
        table_name="case_flags",
        postgresql_where=sa.text("resolved_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.drop_index(op.f("ix_case_flags_inbound_item_id"), table_name="case_flags")
    op.drop_index(op.f("ix_case_flags_case_id"), table_name="case_flags")
    op.drop_table("case_flags")
    op.drop_index("ix_case_threads_source_thread_key", table_name="case_threads")
    op.drop_table("case_threads")
