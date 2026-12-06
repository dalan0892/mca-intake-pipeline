"""inbound email fields and attachments

Headers an email needs for dedup and case lookup (Message-ID, In-Reply-To, References,
subject, all headers), what is known about its attachments, and room for long Message-IDs in
external ids and thread keys.

Revision ID: 6eb4e40ae194
Revises: 0703b83ab214
Create Date: 2026-12-06 16:43:23.852433+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "6eb4e40ae194"
down_revision: str | None = "0703b83ab214"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "inbound_attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("inbound_item_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=255), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_inbound_attachments_sha256_hex")
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_inbound_attachments_position_non_negative")
        ),
        sa.CheckConstraint("size >= 0", name=op.f("ck_inbound_attachments_size_non_negative")),
        sa.ForeignKeyConstraint(
            ["inbound_item_id"],
            ["inbound_items.id"],
            name=op.f("fk_inbound_attachments_inbound_item_id_inbound_items"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inbound_attachments")),
        sa.UniqueConstraint(
            "inbound_item_id",
            "position",
            name=op.f("uq_inbound_attachments_inbound_item_id_position"),
        ),
    )
    op.create_index(
        op.f("ix_inbound_attachments_sha256"), "inbound_attachments", ["sha256"], unique=False
    )
    op.alter_column(
        "case_threads",
        "thread_key",
        existing_type=sa.VARCHAR(length=255),
        type_=sa.String(length=998),
        existing_nullable=False,
    )
    op.alter_column(
        "cases",
        "thread_key",
        existing_type=sa.VARCHAR(length=255),
        type_=sa.String(length=998),
        existing_nullable=True,
    )
    op.add_column("inbound_items", sa.Column("message_id", sa.String(length=998), nullable=True))
    op.add_column("inbound_items", sa.Column("in_reply_to", sa.String(length=998), nullable=True))
    op.add_column(
        "inbound_items",
        sa.Column(
            "references",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.add_column(
        "inbound_items", sa.Column("subject", sa.Text(), server_default="", nullable=False)
    )
    op.add_column(
        "inbound_items",
        sa.Column(
            "headers",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.alter_column(
        "inbound_items",
        "external_id",
        existing_type=sa.VARCHAR(length=255),
        type_=sa.String(length=998),
        existing_nullable=False,
    )
    op.alter_column(
        "inbound_items",
        "thread_key",
        existing_type=sa.VARCHAR(length=255),
        type_=sa.String(length=998),
        existing_nullable=True,
    )
    op.create_unique_constraint(
        op.f("uq_inbound_items_message_id"), "inbound_items", ["message_id"]
    )


def downgrade() -> None:
    op.drop_constraint(op.f("uq_inbound_items_message_id"), "inbound_items", type_="unique")
    op.alter_column(
        "inbound_items",
        "thread_key",
        existing_type=sa.String(length=998),
        type_=sa.VARCHAR(length=255),
        existing_nullable=True,
    )
    op.alter_column(
        "inbound_items",
        "external_id",
        existing_type=sa.String(length=998),
        type_=sa.VARCHAR(length=255),
        existing_nullable=False,
    )
    op.drop_column("inbound_items", "headers")
    op.drop_column("inbound_items", "subject")
    op.drop_column("inbound_items", "references")
    op.drop_column("inbound_items", "in_reply_to")
    op.drop_column("inbound_items", "message_id")
    op.alter_column(
        "cases",
        "thread_key",
        existing_type=sa.String(length=998),
        type_=sa.VARCHAR(length=255),
        existing_nullable=True,
    )
    op.alter_column(
        "case_threads",
        "thread_key",
        existing_type=sa.String(length=998),
        type_=sa.VARCHAR(length=255),
        existing_nullable=False,
    )
    op.drop_index(op.f("ix_inbound_attachments_sha256"), table_name="inbound_attachments")
    op.drop_table("inbound_attachments")
