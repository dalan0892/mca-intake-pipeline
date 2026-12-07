"""events type check

`events.type` accepts only the event types of `mca_intake.domain.EventType`.

Revision ID: e1c07c273bfb
Revises: 8d2e4f6a1c35
Create Date: 2026-12-07 10:00:00.000000+00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "e1c07c273bfb"
down_revision: str | None = "8d2e4f6a1c35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_check_constraint(
        op.f("ck_events_type"),
        "events",
        "type IN ('inbound_received', 'case_created', 'case_linked', 'noise_received', "
        "'flag_raised')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_events_type"), "events", type_="check")
