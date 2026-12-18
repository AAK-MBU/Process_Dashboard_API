"""Step-status fra Spiffs event stream og notifikationer.

- ``process_step_run.spiff_task_guid``: Spiff-tasken (``task_id``), step-runnet står for.
  Unik pr. kørsel (filtreret indeks, så rækker uden task er tilladt).
- ``process_step_run.spiff_last_state_change``: Spiffs tidspunkt for den tilstand,
  step-runnet viser; ældre hændelser ignoreres.
- ``spiff_event``: hændelserne fra Spiffs event stream.
- ``notification_rule``, ``notification_outbox`` og ``group_mailbox``.
- Hver eksisterende proces får reglen ``step_ready`` → ``assignees``.

Revision ID: 0007_event_status_notifications
Revises: 0006_deadlines_names
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_event_status_notifications"
down_revision: str | None = "0006_deadlines_names"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NOT_NULL_GUID = "spiff_task_guid IS NOT NULL"


def _event_enum() -> sa.Enum:
    return sa.Enum(
        "STEP_READY",
        "RUN_STARTED",
        "DUE_SOON",
        "OVERDUE",
        "RUN_COMPLETED",
        name="notificationevent",
        length=20,
    )


def upgrade() -> None:
    with op.batch_alter_table("process_step_run") as batch:
        batch.add_column(sa.Column("spiff_task_guid", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("spiff_last_state_change", sa.Float(), nullable=True))
    op.create_index(
        "ux_process_step_run_spiff_task_guid",
        "process_step_run",
        ["run_id", "spiff_task_guid"],
        unique=True,
        mssql_where=sa.text(_NOT_NULL_GUID),
        sqlite_where=sa.text(_NOT_NULL_GUID),
        postgresql_where=sa.text(_NOT_NULL_GUID),
    )

    op.create_table(
        "spiff_event",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=30), nullable=False),
        sa.Column("process_instance_id", sa.String(length=50), nullable=True),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("task_spec", sa.String(length=255), nullable=True),
        sa.Column("task_type", sa.String(length=50), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=True),
        sa.Column("message", sa.String(length=255), nullable=True),
        sa.Column("last_state_change", sa.Float(), nullable=True),
        sa.Column("data", sa.TEXT(), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.TEXT(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_spiff_event_process_instance_id", "spiff_event", ["process_instance_id"])
    op.create_index("ix_spiff_event_task_id", "spiff_event", ["task_id"])
    op.create_index("ix_spiff_event_received_at", "spiff_event", ["received_at"])

    op.create_table(
        "notification_rule",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("process_id", sa.Integer(), nullable=False),
        sa.Column("step_id", sa.Integer(), nullable=True),
        sa.Column("event", _event_enum(), nullable=False),
        sa.Column(
            "recipients",
            sa.Enum(
                "ASSIGNEES",
                "RUN_STARTER",
                "CASE_WORKER",
                "ADDRESS",
                name="notificationrecipients",
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("address", sa.String(length=255), nullable=True),
        sa.Column("offset_days", sa.Integer(), nullable=True),
        sa.Column("template", sa.TEXT(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["process_id"], ["process.id"]),
        sa.ForeignKeyConstraint(["step_id"], ["process_step.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notification_rule_process_id", "notification_rule", ["process_id"])

    op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("dedup_key", sa.String(length=400), nullable=False),
        sa.Column("event", _event_enum(), nullable=False),
        sa.Column("rule_id", sa.Integer(), nullable=True),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("step_run_id", sa.Integer(), nullable=True),
        sa.Column(
            "recipient_type",
            sa.Enum("USER", "GROUP", "ADDRESS", name="recipienttype", length=10),
            nullable=False,
        ),
        sa.Column("recipient", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("body", sa.TEXT(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PENDING", "SENT", "FAILED", name="outboxstatus", length=10),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.TEXT(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["rule_id"], ["notification_rule.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["process_run.id"]),
        sa.ForeignKeyConstraint(["step_run_id"], ["process_step_run.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedup_key"),
    )
    op.create_index("ix_notification_outbox_run_id", "notification_outbox", ["run_id"])
    op.create_index(
        "ix_notification_outbox_status_next", "notification_outbox", ["status", "next_attempt_at"]
    )

    op.create_table(
        "group_mailbox",
        sa.Column("group_key", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("group_key"),
    )

    process = sa.table("process", sa.column("id", sa.Integer), sa.column("deleted_at"))
    rule = sa.table(
        "notification_rule",
        sa.column("process_id", sa.Integer),
        sa.column("event", sa.String),
        sa.column("recipients", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    op.execute(
        sa.insert(rule).from_select(
            ["process_id", "event", "recipients", "enabled", "created_at", "updated_at"],
            sa.select(
                process.c.id,
                sa.literal("STEP_READY"),
                sa.literal("ASSIGNEES"),
                sa.true(),
                sa.func.current_timestamp(),
                sa.func.current_timestamp(),
            ).where(process.c.deleted_at.is_(None)),
        )
    )


def downgrade() -> None:
    op.drop_table("group_mailbox")
    op.drop_index("ix_notification_outbox_status_next", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_run_id", table_name="notification_outbox")
    op.drop_table("notification_outbox")
    op.drop_index("ix_notification_rule_process_id", table_name="notification_rule")
    op.drop_table("notification_rule")
    op.drop_index("ix_spiff_event_received_at", table_name="spiff_event")
    op.drop_index("ix_spiff_event_task_id", table_name="spiff_event")
    op.drop_index("ix_spiff_event_process_instance_id", table_name="spiff_event")
    op.drop_table("spiff_event")
    op.drop_index("ux_process_step_run_spiff_task_guid", table_name="process_step_run")
    with op.batch_alter_table("process_step_run") as batch:
        batch.drop_column("spiff_last_state_change")
        batch.drop_column("spiff_task_guid")
