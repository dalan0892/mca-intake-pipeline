"""inbound raw sha256

`inbound_items.raw_sha256`: the sha256 of the raw email in the file storage, empty for sources
without a raw email.

Revision ID: 4a7c2e9b5d13
Revises: e1c07c273bfb
Create Date: 2026-12-08 10:00:00.000000+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4a7c2e9b5d13"
down_revision: str | None = "e1c07c273bfb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("inbound_items", sa.Column("raw_sha256", sa.String(length=64), nullable=True))
    op.create_check_constraint(
        op.f("ck_inbound_items_raw_sha256_hex"),
        "inbound_items",
        "raw_sha256 ~ '^[0-9a-f]{64}$'",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_inbound_items_raw_sha256_hex"), "inbound_items", type_="check")
    op.drop_column("inbound_items", "raw_sha256")
