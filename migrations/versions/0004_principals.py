"""API v2: adgang via principaler (personer og sikkerhedsgrupper).

- ``case_access`` (én række pr. az-ident) erstattes af ``case_principal`` med
  ``principal_type`` (``user`` | ``group``) og ``principal``. Eksisterende rækker flyttes
  over som ``user``.
- ``process_run_participant.az_ident`` bliver til ``principal`` (VARCHAR(100)) med en ny
  kolonne ``principal_type``. Eksisterende rækker bliver ``user``.
- ``case.principals_synced_at``: hvornår sagens principaler sidst blev hentet.
- Ny tabel ``user_group_cache``: brugerens sikkerhedsgrupper fra seneste login.
- Testdata: ``mock_case_system_case.groups`` og ny tabel ``mock_security_group_member``.

Revision ID: 0004_principals
Revises: 0003_workflow_message_name
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_principals"
down_revision: str | None = "0003_workflow_message_name"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _principal_type() -> sa.Enum:
    return sa.Enum("user", "group", name="principaltype", length=10)


def upgrade() -> None:
    op.create_table(
        "case_principal",
        sa.Column("case_system", sa.String(length=50), nullable=False),
        sa.Column("case_id", sa.String(length=100), nullable=False),
        sa.Column("principal_type", _principal_type(), nullable=False),
        sa.Column("principal", sa.String(length=100), nullable=False),
        sa.PrimaryKeyConstraint("case_system", "case_id", "principal_type", "principal"),
    )
    op.create_index("ix_case_principal_principal", "case_principal", ["principal"])
    op.execute(
        "INSERT INTO case_principal (case_system, case_id, principal_type, principal) "
        "SELECT case_system, case_id, 'user', az_ident FROM case_access"
    )
    op.drop_index("ix_case_access_az_ident", table_name="case_access")
    op.drop_table("case_access")

    op.drop_index("ix_process_run_participant_az_ident", table_name="process_run_participant")
    with op.batch_alter_table("process_run_participant") as batch:
        batch.alter_column(
            "az_ident",
            new_column_name="principal",
            existing_type=sa.String(length=50),
            existing_nullable=False,
        )
    with op.batch_alter_table("process_run_participant") as batch:
        batch.alter_column(
            "principal",
            type_=sa.String(length=100),
            existing_type=sa.String(length=50),
            existing_nullable=False,
        )
        batch.add_column(sa.Column("principal_type", _principal_type(), nullable=True))
    op.execute("UPDATE process_run_participant SET principal_type = 'user'")
    with op.batch_alter_table("process_run_participant") as batch:
        batch.alter_column("principal_type", existing_type=_principal_type(), nullable=False)
    op.create_index(
        "ix_process_run_participant_principal", "process_run_participant", ["principal"]
    )

    with op.batch_alter_table("case") as batch:
        batch.add_column(sa.Column("principals_synced_at", sa.DateTime(), nullable=True))

    op.create_table(
        "user_group_cache",
        sa.Column("az_ident", sa.String(length=50), nullable=False),
        sa.Column("groups", sa.TEXT(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("az_ident"),
    )

    with op.batch_alter_table("mock_case_system_case") as batch:
        batch.add_column(sa.Column("groups", sa.TEXT(), nullable=True))

    op.create_table(
        "mock_security_group_member",
        sa.Column("group_key", sa.String(length=100), nullable=False),
        sa.Column("az_ident", sa.String(length=50), nullable=False),
        sa.PrimaryKeyConstraint("group_key", "az_ident"),
    )
    op.create_index(
        "ix_mock_security_group_member_az_ident", "mock_security_group_member", ["az_ident"]
    )


def downgrade() -> None:
    """Grupperækker kan ikke flyttes tilbage og slettes; personrækker bevares."""
    op.drop_index("ix_mock_security_group_member_az_ident", table_name="mock_security_group_member")
    op.drop_table("mock_security_group_member")
    with op.batch_alter_table("mock_case_system_case") as batch:
        batch.drop_column("groups")
    op.drop_table("user_group_cache")
    with op.batch_alter_table("case") as batch:
        batch.drop_column("principals_synced_at")

    op.drop_index("ix_process_run_participant_principal", table_name="process_run_participant")
    op.execute("DELETE FROM process_run_participant WHERE principal_type <> 'user'")
    with op.batch_alter_table("process_run_participant") as batch:
        batch.drop_column("principal_type")
    with op.batch_alter_table("process_run_participant") as batch:
        batch.alter_column(
            "principal",
            type_=sa.String(length=50),
            existing_type=sa.String(length=100),
            existing_nullable=False,
        )
    with op.batch_alter_table("process_run_participant") as batch:
        batch.alter_column(
            "principal",
            new_column_name="az_ident",
            existing_type=sa.String(length=50),
            existing_nullable=False,
        )
    op.create_index("ix_process_run_participant_az_ident", "process_run_participant", ["az_ident"])

    op.create_table(
        "case_access",
        sa.Column("case_system", sa.String(length=50), nullable=False),
        sa.Column("case_id", sa.String(length=100), nullable=False),
        sa.Column("az_ident", sa.String(length=50), nullable=False),
        sa.PrimaryKeyConstraint("case_system", "case_id", "az_ident"),
    )
    op.create_index("ix_case_access_az_ident", "case_access", ["az_ident"], unique=False)
    op.execute(
        "INSERT INTO case_access (case_system, case_id, az_ident) "
        "SELECT case_system, case_id, principal FROM case_principal "
        "WHERE principal_type = 'user'"
    )
    op.drop_index("ix_case_principal_principal", table_name="case_principal")
    op.drop_table("case_principal")
