"""workflow_type.spiff_message_name: start af Spiff-instanser med data via besked.

Revision ID: 0003_workflow_message_name
Revises: 0002_v2_cases
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_workflow_message_name"
down_revision: str | None = "0002_v2_cases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_type") as batch:
        batch.add_column(sa.Column("spiff_message_name", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("workflow_type") as batch:
        batch.drop_column("spiff_message_name")
