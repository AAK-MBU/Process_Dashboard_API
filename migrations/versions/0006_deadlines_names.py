"""Tidsfrist pr. step og barnets navn på sagen.

- ``process_step_run.due_date``: tidsfristen for steppet, sat fra startformularen.
- ``case.navn`` og ``mock_case_system_case.navn``: navnet på sagens primære part (barnet).

Revision ID: 0006_deadlines_names
Revises: 0005_step_outcome
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_deadlines_names"
down_revision: str | None = "0005_step_outcome"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("process_step_run") as batch:
        batch.add_column(sa.Column("due_date", sa.Date(), nullable=True))
    with op.batch_alter_table("case") as batch:
        batch.add_column(sa.Column("navn", sa.String(length=255), nullable=True))
    with op.batch_alter_table("mock_case_system_case") as batch:
        batch.add_column(sa.Column("navn", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("mock_case_system_case") as batch:
        batch.drop_column("navn")
    with op.batch_alter_table("case") as batch:
        batch.drop_column("navn")
    with op.batch_alter_table("process_step_run") as batch:
        batch.drop_column("due_date")
