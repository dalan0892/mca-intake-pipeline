"""inbound decision columns

The decision recorded for an email, its target case and the flag it raised, so a repeated
decision is recognised by what was decided rather than by flags or events other calls add.

Revision ID: 8d2e4f6a1c35
Revises: 3b1f9c2d7a40
Create Date: 2026-12-06 18:45:00.000000+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d2e4f6a1c35"
down_revision: str | None = "3b1f9c2d7a40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("inbound_items", sa.Column("decision", sa.String(length=20), nullable=True))
    op.add_column("inbound_items", sa.Column("decision_case_id", sa.Uuid(), nullable=True))
    op.add_column("inbound_items", sa.Column("decision_flag_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_inbound_items_decision_case_id_cases"),
        "inbound_items",
        "cases",
        ["decision_case_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_inbound_items_decision"),
        "inbound_items",
        "decision IN ('link', 'new_case', 'noise', 'flag')",
    )


def downgrade() -> None:
    # Without these columns a decided email looks undecided, and a retried decision would
    # apply its effects a second time; refuse rather than lose that.
    # Block decision writes until this transaction ends, so the count sees every decision.
    op.execute("LOCK TABLE inbound_items IN SHARE ROW EXCLUSIVE MODE")
    decided = op.get_bind().execute(
        sa.text("SELECT count(*) FROM inbound_items WHERE decision IS NOT NULL")
    )
    if decided.scalar_one():
        raise RuntimeError("inbound_items holds recorded decisions; downgrade would lose them")
    op.drop_constraint(op.f("ck_inbound_items_decision"), "inbound_items", type_="check")
    op.drop_constraint(
        op.f("fk_inbound_items_decision_case_id_cases"), "inbound_items", type_="foreignkey"
    )
    op.drop_column("inbound_items", "decision_flag_id")
    op.drop_column("inbound_items", "decision_case_id")
    op.drop_column("inbound_items", "decision")
