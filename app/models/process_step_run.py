"""ProcessStepRun models."""

from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import JSON, Enum, Index, String, event, text
from sqlmodel import Column, Field, Relationship, SQLModel

from app.models.base import TimestampsMixin
from app.models.enums import StepRunStatus
from app.models.process_run import UnicodeJSON

if TYPE_CHECKING:
    from app.models.process_run import ProcessRun
    from app.models.process_step import ProcessStep


class ProcessStepRunBase(SQLModel):
    """Base model for ProcessStepRun."""

    status: StepRunStatus = Field(
        default=StepRunStatus.PENDING,
        sa_type=Enum(StepRunStatus, length=25),
        max_length=25,
    )
    started_at: datetime | None = Field(default=None)
    finished_at: datetime | None = Field(default=None)
    failure: dict[str, Any] | None = Field(default=None, sa_column=Column(UnicodeJSON))
    run_id: int | None = Field(default=None, foreign_key="process_run.id")
    step_id: int | None = Field(default=None, foreign_key="process_step.id")
    step_index: int | None = Field(default=None, ge=0)
    last_modified_by: str | None = Field(
        default=None,
        sa_column=Column(String(255), nullable=True, index=True),
        description="User who last modified this record",
    )

    can_rerun: bool = Field(
        default=False, description="Whether this specific step run can be rerun"
    )
    rerun_config: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON),
        description="Configuration for how to rerun this specific step",
    )
    rerun_count: int = Field(default=0, description="Number of times this step has been rerun")
    max_reruns: int = Field(default=3, description="Maximum number of reruns allowed")


class ProcessStepRun(ProcessStepRunBase, TimestampsMixin, table=True):
    """ProcessStepRun database model."""

    __tablename__ = "process_step_run"
    __table_args__ = (
        Index("ix_process_step_run_run_id_step_id", "run_id", "step_id"),
        # Én Spiff-task = ét step-run. Filtreret, fordi SQL Server ellers kun tillader én NULL.
        Index(
            "ux_process_step_run_spiff_task_guid",
            "run_id",
            "spiff_task_guid",
            unique=True,
            mssql_where=text("spiff_task_guid IS NOT NULL"),
            sqlite_where=text("spiff_task_guid IS NOT NULL"),
            postgresql_where=text("spiff_task_guid IS NOT NULL"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    deleted_at: datetime | None = Field(
        default=None, index=True, description="Soft delete timestamp"
    )
    outcome: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(UnicodeJSON),
        description="What was decided in the step (see StepOutcome in app/models/v2.py)",
    )
    due_date: date | None = Field(
        default=None,
        description="Deadline for the step (a date in Danish time), from the start form",
    )
    spiff_task_guid: str | None = Field(
        default=None,
        max_length=36,
        description="The Spiff task (task_id/guid) this step run stands for",
    )
    spiff_last_state_change: float | None = Field(
        default=None,
        description="Spiff's time (epoch) of the task state the step run shows; orders events",
    )

    run: Optional["ProcessRun"] = Relationship(back_populates="steps")
    step: Optional["ProcessStep"] = Relationship()


class ProcessStepRunCreate(SQLModel):
    """Schema for creating a process step run."""

    step_id: int
    step_index: int | None = Field(default=None, ge=0)
    run_id: int


class ProcessStepRunUpdate(SQLModel):
    """Schema for updating a process step run."""

    status: StepRunStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    failure: dict[str, Any] | None = None
    rerun_config: dict[str, Any] | None = None
    last_modified_by: str | None = None


class ProcessStepRunPublic(ProcessStepRunBase):
    """Public schema for ProcessStepRun."""

    id: int
    created_at: datetime
    updated_at: datetime


@event.listens_for(ProcessStepRun, "before_update")
def set_finished_at(mapper, connection, target):
    """Automatically set finished_at when status indicates completion."""
    finished_statuses = [StepRunStatus.SUCCESS, StepRunStatus.FAILED]
    if target.status in finished_statuses and target.finished_at is None:
        target.finished_at = datetime.now(timezone.utc)


@event.listens_for(ProcessStepRun, "before_update")
def set_started_at(mapper, connection, target):
    """Automatically set started_at when status changes to running or action_required."""
    active = (StepRunStatus.RUNNING, StepRunStatus.ACTION_REQUIRED)
    if target.status in active and target.started_at is None:
        target.started_at = datetime.now(timezone.utc)


@event.listens_for(ProcessStepRun, "before_update")
def reset_result_on_rerun(mapper, connection, target):
    """Clear failure and outcome when status is set to PENDING or RUNNING."""
    rerun_statuses = [StepRunStatus.PENDING, StepRunStatus.RUNNING]
    if target.status in rerun_statuses:
        target.failure = None
        target.outcome = None
