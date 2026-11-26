"""Baseline: skemaet i Process_Dashboard_API 2.18.0 (origin/main).

En eksisterende database fra 2.18.0, oprettet af SQLModel"s create_all, markeres med
``alembic stamp 0001_baseline`` i stedet for at køre denne migration.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_key",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("key_prefix", sa.String(length=8), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("usage_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_api_key_key_hash"), "api_key", ["key_hash"], unique=True)
    op.create_table(
        "process",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("meta", sa.TEXT(), nullable=True),
        sa.Column("retention_months", sa.Integer(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_process_deleted_at"), "process", ["deleted_at"], unique=False)
    op.create_index(op.f("ix_process_name"), "process", ["name"], unique=False)
    op.create_table(
        "audit_log",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_email", sa.String(length=255), nullable=True),
        sa.Column("action", sa.String(length=255), nullable=True),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=500), nullable=False),
        sa.Column("query_params", sa.TEXT(), nullable=True),
        sa.Column("api_key_id", sa.Integer(), nullable=True),
        sa.Column("api_key_name", sa.String(length=100), nullable=True),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.String(length=500), nullable=True),
        sa.Column("error_message", sa.String(length=1000), nullable=True),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["api_key.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audit_log_action"), "audit_log", ["action"], unique=False)
    op.create_index(op.f("ix_audit_log_api_key_id"), "audit_log", ["api_key_id"], unique=False)
    op.create_index(op.f("ix_audit_log_path"), "audit_log", ["path"], unique=False)
    op.create_index(op.f("ix_audit_log_status_code"), "audit_log", ["status_code"], unique=False)
    op.create_index(op.f("ix_audit_log_user_email"), "audit_log", ["user_email"], unique=False)
    op.create_table(
        "process_run",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("meta", sa.TEXT(), nullable=True),
        sa.Column("entity_id", sa.String(length=100), nullable=False),
        sa.Column("entity_name", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "RUNNING",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                name="processrunstatus",
                length=9,
            ),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("process_id", sa.Integer(), nullable=True),
        sa.Column("is_neutralized", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("scheduled_deletion_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["process_id"],
            ["process.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_process_run_deleted_at"), "process_run", ["deleted_at"], unique=False)
    op.create_index(op.f("ix_process_run_entity_id"), "process_run", ["entity_id"], unique=False)
    op.create_index(
        op.f("ix_process_run_is_neutralized"), "process_run", ["is_neutralized"], unique=False
    )
    op.create_index(
        op.f("ix_process_run_scheduled_deletion_at"),
        "process_run",
        ["scheduled_deletion_at"],
        unique=False,
    )
    op.create_index(op.f("ix_process_run_status"), "process_run", ["status"], unique=False)
    op.create_table(
        "process_step",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("process_id", sa.Integer(), nullable=True),
        sa.Column("is_rerunnable", sa.Boolean(), nullable=False),
        sa.Column("rerun_config", sa.TEXT(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["process_id"],
            ["process.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_process_step_deleted_at"), "process_step", ["deleted_at"], unique=False
    )
    op.create_index(op.f("ix_process_step_name"), "process_step", ["name"], unique=False)
    op.create_table(
        "process_step_run",
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "RUNNING",
                "SUCCESS",
                "FAILED",
                "CANCELLED",
                "OPTIONAL",
                name="steprunstatus",
                length=9,
            ),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("failure", sa.TEXT(), nullable=True),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("step_id", sa.Integer(), nullable=True),
        sa.Column("step_index", sa.Integer(), nullable=True),
        sa.Column("last_modified_by", sa.String(length=255), nullable=True),
        sa.Column("can_rerun", sa.Boolean(), nullable=False),
        sa.Column("rerun_config", sa.JSON(), nullable=True),
        sa.Column("rerun_count", sa.Integer(), nullable=False),
        sa.Column("max_reruns", sa.Integer(), nullable=False),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["process_run.id"],
        ),
        sa.ForeignKeyConstraint(
            ["step_id"],
            ["process_step.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_process_step_run_deleted_at"), "process_step_run", ["deleted_at"], unique=False
    )
    op.create_index(
        op.f("ix_process_step_run_last_modified_by"),
        "process_step_run",
        ["last_modified_by"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_process_step_run_last_modified_by"), table_name="process_step_run")
    op.drop_index(op.f("ix_process_step_run_deleted_at"), table_name="process_step_run")
    op.drop_table("process_step_run")
    op.drop_index(op.f("ix_process_step_name"), table_name="process_step")
    op.drop_index(op.f("ix_process_step_deleted_at"), table_name="process_step")
    op.drop_table("process_step")
    op.drop_index(op.f("ix_process_run_status"), table_name="process_run")
    op.drop_index(op.f("ix_process_run_scheduled_deletion_at"), table_name="process_run")
    op.drop_index(op.f("ix_process_run_is_neutralized"), table_name="process_run")
    op.drop_index(op.f("ix_process_run_entity_id"), table_name="process_run")
    op.drop_index(op.f("ix_process_run_deleted_at"), table_name="process_run")
    op.drop_table("process_run")
    op.drop_index(op.f("ix_audit_log_user_email"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_status_code"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_path"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_api_key_id"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_action"), table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index(op.f("ix_process_name"), table_name="process")
    op.drop_index(op.f("ix_process_deleted_at"), table_name="process")
    op.drop_table("process")
    op.drop_index(op.f("ix_api_key_key_hash"), table_name="api_key")
    op.drop_table("api_key")
