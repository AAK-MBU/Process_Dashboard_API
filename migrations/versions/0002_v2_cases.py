"""API v2: sager, adgang, deltagere, workflowtyper og Spiff-instans på kørsler.

Kun tilføjelser, så v1 virker uændret:

- ``process_run``: ``case_system``, ``case_id`` (sammensat indeks) og
  ``spiff_instance_id``, alle nullable.
- ``process_step``: ``meta`` (nullable JSON-tekst) med fx ``spiff_task_spec`` og ``icon``.
- ``process_step_run.status``: VARCHAR(9) → VARCHAR(25), så ``ACTION_REQUIRED`` kan
  gemmes. På SQL Server fjernes indekset ``ix_process_step_run_step_id_status`` fra
  ``scripts/create_run_indexes.sql`` midlertidigt, hvis det findes, fordi SQL Server ikke
  ændrer en kolonne, et indeks bruger. Nyt indeks på ``(run_id, step_id)``.
- Nye tabeller: ``case``, ``case_access``, ``process_run_participant``, ``workflow_type``
  og ``mock_case_system_case``.

Revision ID: 0002_v2_cases
Revises: 0001_baseline
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_v2_cases"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STEP_STATUS_MSSQL_UP = """
DECLARE @had_status_ix BIT = 0;
IF EXISTS (SELECT 1 FROM sys.indexes
           WHERE name = 'ix_process_step_run_step_id_status'
             AND object_id = OBJECT_ID('dbo.process_step_run'))
BEGIN
    SET @had_status_ix = 1;
    DROP INDEX ix_process_step_run_step_id_status ON dbo.process_step_run;
END;
ALTER TABLE dbo.process_step_run ALTER COLUMN status VARCHAR(25) NOT NULL;
IF @had_status_ix = 1
    CREATE INDEX ix_process_step_run_step_id_status
        ON dbo.process_step_run (step_id, status) INCLUDE (run_id)
"""

_STEP_STATUS_MSSQL_DOWN = """
DECLARE @had_status_ix BIT = 0;
IF EXISTS (SELECT 1 FROM sys.indexes
           WHERE name = 'ix_process_step_run_step_id_status'
             AND object_id = OBJECT_ID('dbo.process_step_run'))
BEGIN
    SET @had_status_ix = 1;
    DROP INDEX ix_process_step_run_step_id_status ON dbo.process_step_run;
END;
ALTER TABLE dbo.process_step_run ALTER COLUMN status VARCHAR(9) NOT NULL;
IF @had_status_ix = 1
    CREATE INDEX ix_process_step_run_step_id_status
        ON dbo.process_step_run (step_id, status) INCLUDE (run_id)
"""


def upgrade() -> None:
    with op.batch_alter_table("process_run") as batch:
        batch.add_column(sa.Column("case_system", sa.String(length=50), nullable=True))
        batch.add_column(sa.Column("case_id", sa.String(length=100), nullable=True))
        batch.add_column(sa.Column("spiff_instance_id", sa.String(length=100), nullable=True))
        batch.create_index("ix_process_run_case", ["case_system", "case_id"], unique=False)

    with op.batch_alter_table("process_step") as batch:
        batch.add_column(sa.Column("meta", sa.TEXT(), nullable=True))

    if op.get_context().dialect.name == "mssql":
        op.execute(_STEP_STATUS_MSSQL_UP)
    else:
        # SQLite håndhæver ikke VARCHAR-længder; batch-tabellen får blot den nye type.
        with op.batch_alter_table("process_step_run") as batch:
            batch.alter_column(
                "status",
                existing_type=sa.String(length=9),
                type_=sa.String(length=25),
                existing_nullable=False,
            )
    with op.batch_alter_table("process_step_run") as batch:
        batch.create_index(
            "ix_process_step_run_run_id_step_id", ["run_id", "step_id"], unique=False
        )

    op.create_table(
        "case",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("case_system", sa.String(length=50), nullable=False),
        sa.Column("case_id", sa.String(length=100), nullable=False),
        sa.Column("case_number", sa.String(length=100), nullable=True),
        sa.Column("enhed", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(length=50), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("case_system", "case_id", name="uq_case_system_id"),
    )
    op.create_index("ix_case_case_number", "case", ["case_number"], unique=False)
    op.create_index("ix_case_enhed", "case", ["enhed"], unique=False)

    op.create_table(
        "case_access",
        sa.Column("case_system", sa.String(length=50), nullable=False),
        sa.Column("case_id", sa.String(length=100), nullable=False),
        sa.Column("az_ident", sa.String(length=50), nullable=False),
        sa.PrimaryKeyConstraint("case_system", "case_id", "az_ident"),
    )
    op.create_index("ix_case_access_az_ident", "case_access", ["az_ident"], unique=False)

    op.create_table(
        "process_run_participant",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("az_ident", sa.String(length=50), nullable=False),
        sa.Column("step_id", sa.Integer(), nullable=True),
        sa.Column(
            "access", sa.Enum("VIEW", "ACT", name="participantaccess", length=10), nullable=False
        ),
        sa.Column("valid_from", sa.DateTime(), nullable=True),
        sa.Column("valid_to", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["process_run.id"]),
        sa.ForeignKeyConstraint(["step_id"], ["process_step.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_process_run_participant_az_ident", "process_run_participant", ["az_ident"])
    op.create_index("ix_process_run_participant_run_id", "process_run_participant", ["run_id"])

    op.create_table(
        "workflow_type",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("case_system", sa.String(length=50), nullable=False),
        sa.Column("process_id", sa.Integer(), nullable=False),
        sa.Column("spiff_model", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(["process_id"], ["process.id"]),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index("ix_workflow_type_case_system", "workflow_type", ["case_system"])

    op.create_table(
        "mock_case_system_case",
        sa.Column("case_system", sa.String(length=50), nullable=False),
        sa.Column("case_id", sa.String(length=100), nullable=False),
        sa.Column("case_number", sa.String(length=100), nullable=False),
        sa.Column("enhed", sa.String(length=255), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("access", sa.TEXT(), nullable=True),
        sa.PrimaryKeyConstraint("case_system", "case_id"),
    )
    op.create_index(
        "ix_mock_case_system_case_case_number", "mock_case_system_case", ["case_number"]
    )


def downgrade() -> None:
    op.drop_index("ix_mock_case_system_case_case_number", table_name="mock_case_system_case")
    op.drop_table("mock_case_system_case")
    op.drop_index("ix_workflow_type_case_system", table_name="workflow_type")
    op.drop_table("workflow_type")
    op.drop_index("ix_process_run_participant_run_id", table_name="process_run_participant")
    op.drop_index("ix_process_run_participant_az_ident", table_name="process_run_participant")
    op.drop_table("process_run_participant")
    op.drop_index("ix_case_access_az_ident", table_name="case_access")
    op.drop_table("case_access")
    op.drop_index("ix_case_enhed", table_name="case")
    op.drop_index("ix_case_case_number", table_name="case")
    op.drop_table("case")

    with op.batch_alter_table("process_step_run") as batch:
        batch.drop_index("ix_process_step_run_run_id_step_id")
    if op.get_context().dialect.name == "mssql":
        op.execute(_STEP_STATUS_MSSQL_DOWN)

    with op.batch_alter_table("process_step") as batch:
        batch.drop_column("meta")

    with op.batch_alter_table("process_run") as batch:
        batch.drop_index("ix_process_run_case")
        batch.drop_column("spiff_instance_id")
        batch.drop_column("case_id")
        batch.drop_column("case_system")
