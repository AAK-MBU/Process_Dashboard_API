"""Udfald på step-kørsler: ``process_step_run.outcome`` (JSON som tekst, valgfri).

Revision ID: 0005_step_outcome
Revises: 0004_principals
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_step_outcome"
down_revision: str | None = "0004_principals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("process_step_run") as batch:
        batch.add_column(sa.Column("outcome", sa.TEXT(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("process_step_run") as batch:
        batch.drop_column("outcome")
