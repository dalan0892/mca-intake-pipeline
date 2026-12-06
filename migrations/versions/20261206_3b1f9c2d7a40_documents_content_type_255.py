"""documents content type 255

A document keeps the content type of the attachment it came from, which can be as long.

Revision ID: 3b1f9c2d7a40
Revises: 6eb4e40ae194
Create Date: 2026-12-06 18:30:00.000000+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3b1f9c2d7a40"
down_revision: str | None = "6eb4e40ae194"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "documents",
        "content_type",
        existing_type=sa.String(length=100),
        type_=sa.String(length=255),
        existing_nullable=False,
    )


def downgrade() -> None:
    # Longer values would not fit the narrower column; they are cut to its length.
    op.alter_column(
        "documents",
        "content_type",
        existing_type=sa.String(length=255),
        type_=sa.String(length=100),
        existing_nullable=False,
        postgresql_using="left(content_type, 100)",
    )
