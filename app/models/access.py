"""Tabeller for sager og adgangsstyring i API v2.

En kørsel hører til en sag via ``process_run.case_system`` og ``process_run.case_id``.
To tabeller afgør, hvilke kørsler en bruger (identificeret ved az-ident) kan se:

- ``case_access``: én række pr. (sagssystem, sag, az-ident), som har adgang til sagen
  i sagssystemet. Rækkerne hentes fra sagssystemets klient, første gang sagen åbnes.
- ``process_run_participant``: personer, der er tilknyttet en kørsel eller et bestemt
  step i den, uanset sagsadgang.

En kørsel er synlig, når brugeren har adgang til kørslens sag ELLER står som aktiv
deltager på kørslen. En kørsel uden sag kan kun ses via deltagertabellen.

``case`` holder de sager, API'et kender, med sagsnummer og enhed. ``workflow_type``
holder de workflows, der kan startes på en sag. ``mock_case_system_case`` er testdata
for sagssystemets klient (``TestDataCaseSystemClient``).
"""

import re
from datetime import datetime
from enum import Enum
from typing import Any

from sqlalchemy import Column, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, SQLModel

from app.models.base import TimestampsMixin
from app.models.process_run import UnicodeJSON
from app.utils.datetime_utils import utc_now

# Et az-ident er bogstaver og cifre (fx az12345). Punktum, bindestreg og underscore
# tillades, så testbrugere og servicekonti kan bruge samme felt.
_AZ_IDENT = re.compile(r"^[A-Za-z0-9._-]{1,50}$")


def normalize_az_ident(value: str) -> str:
    """Trim og skriv et az-ident med små bogstaver, så opslag ikke afhænger af casing.

    Raises:
        ValueError: Hvis værdien er tom eller indeholder andet end bogstaver, cifre,
            punktum, bindestreg og underscore
    """
    cleaned = (value or "").strip()
    if not _AZ_IDENT.match(cleaned):
        raise ValueError(
            "Invalid az-ident: use 1-50 letters, digits, '.', '-' or '_' (e.g. 'az12345')"
        )
    return cleaned.lower()


class ParticipantAccess(str, Enum):
    """Hvad en deltager må på kørslen eller steppet."""

    VIEW = "view"
    ACT = "act"


class AccessSource(str, Enum):
    """Den vej, en bruger har fået adgang til en kørsel ad."""

    CASE = "case"
    PARTICIPANT = "participant"


class CaseAccess(SQLModel, table=True):
    """Brugeren med ``az_ident`` har adgang til sagen i sagssystemet."""

    __tablename__ = "case_access"

    case_system: str = Field(max_length=50, primary_key=True)
    case_id: str = Field(max_length=100, primary_key=True)
    az_ident: str = Field(max_length=50, primary_key=True, index=True)


class Case(SQLModel, table=True):
    """En sag, API'et kender. Oprettes første gang en bruger med adgang åbner den."""

    __tablename__ = "case"
    __table_args__ = (UniqueConstraint("case_system", "case_id", name="uq_case_system_id"),)

    id: int | None = Field(default=None, primary_key=True)
    case_system: str = Field(max_length=50)
    case_id: str = Field(max_length=100)
    case_number: str | None = Field(default=None, max_length=100, index=True)
    enhed: str | None = Field(default=None, max_length=255, index=True)
    created_at: datetime = Field(default_factory=utc_now, nullable=False)
    created_by: str | None = Field(default=None, max_length=50)


class WorkflowType(SQLModel, table=True):
    """Et workflow, der kan startes på en sag i ``case_system``."""

    __tablename__ = "workflow_type"

    key: str = Field(max_length=100, primary_key=True)
    label: str = Field(max_length=255)
    case_system: str = Field(max_length=50, index=True)
    process_id: int = Field(foreign_key="process.id")
    spiff_model: str = Field(max_length=255, description="Spiff-procesmodellens id")
    spiff_message_name: str | None = Field(
        default=None,
        max_length=255,
        description="Besked, der starter modellen med data (message start event)",
    )


class MockCaseSystemCase(SQLModel, table=True):
    """Testdata for sagssystemets klient: en sag med sagsnummer, enhed og adgang."""

    __tablename__ = "mock_case_system_case"

    case_system: str = Field(max_length=50, primary_key=True)
    case_id: str = Field(max_length=100, primary_key=True)
    case_number: str = Field(max_length=100, index=True)
    enhed: str | None = Field(default=None, max_length=255)
    title: str | None = Field(default=None, max_length=255)
    access: list[str] | None = Field(
        default=None,
        sa_column=Column(UnicodeJSON, nullable=True),
        description="az-idents med adgang til sagen",
    )


class ProcessRunParticipant(TimestampsMixin, table=True):
    """En person tilknyttet en kørsel, eventuelt kun et bestemt step i den.

    ``step_id`` er ``None``, når deltageren er tilknyttet hele kørslen. Rækken giver
    kun adgang i perioden ``valid_from``–``valid_to``; tomme grænser er åbne. Tiderne
    gemmes som naiv UTC ligesom resten af databasen.
    """

    __tablename__ = "process_run_participant"

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="process_run.id", index=True)
    az_ident: str = Field(max_length=50, index=True)
    step_id: int | None = Field(default=None, foreign_key="process_step.id")
    access: ParticipantAccess = Field(
        default=ParticipantAccess.VIEW, sa_type=SAEnum(ParticipantAccess, length=10)
    )
    valid_from: datetime | None = Field(default=None)
    valid_to: datetime | None = Field(default=None)
    created_by: str | None = Field(default=None, max_length=255)


# --- Admin-skemaer -----------------------------------------------------------------


class RunCaseSet(SQLModel):
    """Body til at knytte en kørsel til en sag."""

    case_system: str = Field(min_length=1, max_length=50)
    case_id: str = Field(min_length=1, max_length=100)


class RunCasePublic(SQLModel):
    """En kørsels kobling til en sag."""

    run_id: int
    case_system: str
    case_id: str


class ParticipantCreate(SQLModel):
    """Body til at tilknytte en person til en kørsel eller et step."""

    az_ident: str = Field(min_length=1, max_length=50)
    step_id: int | None = Field(
        default=None, description="Step (process_step.id) personen er tildelt; tom = hele kørslen"
    )
    access: ParticipantAccess = ParticipantAccess.VIEW
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    created_by: str | None = Field(default=None, max_length=255)


class ParticipantPublic(SQLModel):
    """En deltagerrække."""

    id: int
    run_id: int
    az_ident: str
    step_id: int | None
    access: ParticipantAccess
    valid_from: datetime | None
    valid_to: datetime | None
    created_by: str | None
    created_at: datetime


class CaseAccessRow(SQLModel):
    """En række i ``case_access``."""

    case_system: str = Field(min_length=1, max_length=50)
    case_id: str = Field(min_length=1, max_length=100)
    az_ident: str = Field(min_length=1, max_length=50)


class MockCaseCreate(SQLModel):
    """En sag i sagssystemets testdata."""

    case_system: str = Field(min_length=1, max_length=50)
    case_id: str = Field(min_length=1, max_length=100)
    case_number: str = Field(min_length=1, max_length=100)
    enhed: str | None = None
    title: str | None = None
    access: list[str] = Field(default_factory=list)


class WorkflowTypeCreate(SQLModel):
    """Body til at oprette eller ændre en workflowtype."""

    key: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=255)
    case_system: str = Field(min_length=1, max_length=50)
    process_id: int
    spiff_model: str = Field(min_length=1, max_length=255)
    spiff_message_name: str | None = Field(default=None, max_length=255)


def json_list(value: Any) -> list[str]:
    """En JSON-liste af strenge fra en kolonne, der kan være tom."""
    if not value:
        return []
    return [str(item) for item in value]
