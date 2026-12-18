"""Spiff-hændelser og notifikationer (API v2).

- ``spiff_event``: hver hændelse fra Spiffs event stream, gemt før den kvitteres.
- ``notification_rule``: hvornår og til hvem en proces sender mail.
- ``notification_outbox``: beskeder, der skal sendes eller er sendt (også loggen).
- ``group_mailbox``: postkassen for en sikkerhedsgruppe, der står som deltager.

Tider gemmes som naiv UTC ligesom resten af databasen.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import Column, Index, String, event
from sqlalchemy import Enum as SAEnum
from sqlalchemy.types import TEXT
from sqlmodel import Field, SQLModel

from app.models.process import Process
from app.models.process_run import UnicodeJSON


def naive_utc_now() -> datetime:
    """Nu som naiv UTC (databasens tidsformat)."""
    return datetime.now(UTC).replace(tzinfo=None)


class NotificationEvent(str, Enum):
    """Hændelser, en regel kan sende mail ved."""

    STEP_READY = "step_ready"
    RUN_STARTED = "run_started"
    DUE_SOON = "due_soon"
    OVERDUE = "overdue"
    RUN_COMPLETED = "run_completed"


class NotificationRecipients(str, Enum):
    """Modtagere af en regel.

    ``case_worker`` kræver en rolle på ``case_principal``, som ikke findes, og afvises af
    admin-endpointet.
    """

    ASSIGNEES = "assignees"
    RUN_STARTER = "run_starter"
    CASE_WORKER = "case_worker"
    ADDRESS = "address"


class OutboxStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class RecipientType(str, Enum):
    """Hvad ``notification_outbox.recipient`` er: et az-ident, en gruppenøgle eller en
    mailadresse."""

    USER = "user"
    GROUP = "group"
    ADDRESS = "address"


class SpiffEvent(SQLModel, table=True):
    """Én hændelse fra Spiffs event stream.

    ``id`` er hændelsens uuid fra Spiff, så en hændelse, Spiff sender igen, kun gemmes
    én gang. ``processed_at`` sættes, når hændelsen er behandlet; ``error`` holder
    fejlteksten, hvis behandlingen fejlede.
    """

    __tablename__ = "spiff_event"
    __table_args__ = (Index("ix_spiff_event_task_id", "task_id"),)

    id: str = Field(primary_key=True, max_length=36)
    type: str = Field(max_length=30)
    process_instance_id: str | None = Field(default=None, max_length=50, index=True)
    task_id: str | None = Field(default=None, max_length=36)
    task_spec: str | None = Field(default=None, max_length=255)
    task_type: str | None = Field(default=None, max_length=50)
    state: str | None = Field(default=None, max_length=20)
    message: str | None = Field(default=None, max_length=255)
    last_state_change: float | None = Field(default=None)
    data: dict[str, Any] | None = Field(default=None, sa_column=Column(UnicodeJSON))
    received_at: datetime = Field(default_factory=naive_utc_now, index=True)
    processed_at: datetime | None = Field(default=None)
    error: str | None = Field(default=None, sa_column=Column(TEXT, nullable=True))


class NotificationRule(SQLModel, table=True):
    """En regel: ved ``event`` sendes mail til ``recipients`` for processen.

    Uden ``step_id`` gælder reglen alle processens steps. ``address`` bruges kun med
    ``recipients=address``, ``offset_days`` kun med ``due_soon``. ``template`` er en
    valgfri brødtekst med felterne ``{process}``, ``{step}``, ``{case_number}``,
    ``{due_date}`` og ``{link}``.
    """

    __tablename__ = "notification_rule"

    id: int | None = Field(default=None, primary_key=True)
    process_id: int = Field(foreign_key="process.id", index=True)
    step_id: int | None = Field(default=None, foreign_key="process_step.id")
    event: NotificationEvent = Field(sa_type=SAEnum(NotificationEvent, length=20))
    recipients: NotificationRecipients = Field(sa_type=SAEnum(NotificationRecipients, length=20))
    address: str | None = Field(default=None, max_length=255)
    offset_days: int | None = Field(default=None)
    template: str | None = Field(default=None, sa_column=Column(TEXT, nullable=True))
    enabled: bool = Field(default=True)
    created_at: datetime = Field(default_factory=naive_utc_now)
    updated_at: datetime = Field(default_factory=naive_utc_now)


class NotificationOutbox(SQLModel, table=True):
    """En besked i udbakken.

    ``dedup_key`` er unik, så samme besked kun oprettes én gang. ``email`` er adressen,
    beskeden blev sendt til (efter opslag og evt. omdirigering).
    """

    __tablename__ = "notification_outbox"
    __table_args__ = (Index("ix_notification_outbox_status_next", "status", "next_attempt_at"),)

    id: int | None = Field(default=None, primary_key=True)
    dedup_key: str = Field(sa_column=Column(String(400), nullable=False, unique=True))
    event: NotificationEvent = Field(sa_type=SAEnum(NotificationEvent, length=20))
    rule_id: int | None = Field(default=None, foreign_key="notification_rule.id")
    run_id: int | None = Field(default=None, foreign_key="process_run.id", index=True)
    step_run_id: int | None = Field(default=None, foreign_key="process_step_run.id")
    recipient_type: RecipientType = Field(sa_type=SAEnum(RecipientType, length=10))
    recipient: str = Field(max_length=255)
    email: str | None = Field(default=None, max_length=255)
    subject: str = Field(max_length=255)
    body: str = Field(sa_column=Column(TEXT, nullable=False))
    status: OutboxStatus = Field(
        default=OutboxStatus.PENDING, sa_type=SAEnum(OutboxStatus, length=10)
    )
    attempts: int = Field(default=0)
    next_attempt_at: datetime = Field(default_factory=naive_utc_now)
    sent_at: datetime | None = Field(default=None)
    error: str | None = Field(default=None, sa_column=Column(TEXT, nullable=True))
    created_at: datetime = Field(default_factory=naive_utc_now)
    updated_at: datetime = Field(default_factory=naive_utc_now)


class GroupMailbox(SQLModel, table=True):
    """Postkassen, mails til en sikkerhedsgruppe sendes til."""

    __tablename__ = "group_mailbox"

    group_key: str = Field(primary_key=True, max_length=100)
    email: str = Field(max_length=255)
    name: str | None = Field(default=None, max_length=255)


# --- Admin-skemaer -----------------------------------------------------------------


class NotificationRuleIn(BaseModel):
    """En regel, som admin-endpointet tager imod."""

    step_id: int | None = None
    event: NotificationEvent
    recipients: NotificationRecipients
    address: str | None = PydanticField(default=None, max_length=255)
    offset_days: int | None = PydanticField(default=None, ge=0, le=365)
    template: str | None = None
    enabled: bool = True


class NotificationRulePublic(NotificationRuleIn):
    id: int
    process_id: int


class NotificationPublic(BaseModel):
    """En række i udbakken, som admin-endpointet viser den."""

    id: int
    dedup_key: str
    event: NotificationEvent
    rule_id: int | None
    run_id: int | None
    step_run_id: int | None
    recipient_type: RecipientType
    recipient: str
    email: str | None
    subject: str
    body: str
    status: OutboxStatus
    attempts: int
    next_attempt_at: datetime
    sent_at: datetime | None
    error: str | None
    created_at: datetime


class GroupMailboxRow(BaseModel):
    group_key: str = PydanticField(max_length=100)
    email: str = PydanticField(max_length=255)
    name: str | None = PydanticField(default=None, max_length=255)


# --- Standardregel for nye processer ----------------------------------------------------


@event.listens_for(Process, "after_insert")
def _default_rule_for_new_process(mapper, connection, target: Process) -> None:
    """En ny proces får reglen ``step_ready`` → ``assignees`` (kan slås fra bagefter)."""
    now = naive_utc_now()
    connection.execute(
        NotificationRule.__table__.insert().values(
            process_id=target.id,
            step_id=None,
            event=NotificationEvent.STEP_READY,
            recipients=NotificationRecipients.ASSIGNEES,
            enabled=True,
            created_at=now,
            updated_at=now,
        )
    )
