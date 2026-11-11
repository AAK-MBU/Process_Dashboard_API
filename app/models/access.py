"""Modeller for adgangsstyring i API v2.

Tre tabeller afgør, hvilke kørsler en bruger (identificeret ved az-ident) kan se:

- ``process_run_case`` knytter en kørsel til et SBSYS-sagsid.
- ``mock_sbsys_case_access`` er en lokal stand-in for SBSYS' adgangstabel: én række
  pr. (az-ident, sagsid), som brugeren har adgang til i SBSYS.
- ``process_run_participant`` er workflowets egen deltagertabel: personer, der er
  tilknyttet en kørsel eller et bestemt step i den, uanset sagsadgang.

En kørsel er synlig, når brugeren har adgang til kørslens sag i SBSYS-tabellen ELLER
står som aktiv deltager på kørslen.
"""

import re
from datetime import datetime
from enum import Enum

from sqlmodel import Field, SQLModel

from app.models.base import TimestampsMixin
from app.models.process_run import ProcessRunCreate, ProcessRunListItem, ProcessRunPublic

# Et az-ident er bogstaver og cifre (fx AZ12345). Punktum, bindestreg og underscore
# tillades, så testbrugere og servicekonti kan bruge samme felt.
_AZ_IDENT = re.compile(r"^[A-Za-z0-9._-]{1,50}$")


def normalize_az_ident(value: str) -> str:
    """Trim og skriv et az-ident med store bogstaver, så opslag ikke afhænger af casing.

    Raises:
        ValueError: Hvis værdien er tom eller indeholder andet end bogstaver, cifre,
            punktum, bindestreg og underscore
    """
    cleaned = (value or "").strip()
    if not _AZ_IDENT.match(cleaned):
        raise ValueError(
            "Invalid az-ident: use 1-50 letters, digits, '.', '-' or '_' (e.g. 'AZ12345')"
        )
    return cleaned.upper()


class ParticipantAccess(str, Enum):
    """Hvad en deltager må på kørslen eller steppet."""

    VIEW = "view"
    ACT = "act"


class AccessSource(str, Enum):
    """Den vej, en bruger har fået adgang til en kørsel ad."""

    SBSYS = "sbsys"
    PARTICIPANT = "participant"


class ProcessRunCase(TimestampsMixin, table=True):
    """Kobling mellem en kørsel og den SBSYS-sag, kørslen hører til (højst én pr. kørsel)."""

    __tablename__ = "process_run_case"

    run_id: int = Field(foreign_key="process_run.id", primary_key=True)
    sbsys_case_id: str = Field(max_length=100, index=True)


class SbsysCaseAccessMock(SQLModel, table=True):
    """Mock af SBSYS' adgangstabel: brugeren med ``az_ident`` har adgang til sagen."""

    __tablename__ = "mock_sbsys_case_access"

    az_ident: str = Field(max_length=50, primary_key=True)
    sbsys_case_id: str = Field(max_length=100, primary_key=True, index=True)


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
    access: ParticipantAccess = Field(default=ParticipantAccess.VIEW, max_length=10)
    valid_from: datetime | None = Field(default=None)
    valid_to: datetime | None = Field(default=None)
    created_by: str | None = Field(default=None, max_length=255)


# --- Request- og response-skemaer -------------------------------------------------


class RunCaseSet(SQLModel):
    """Body til at knytte en kørsel til en SBSYS-sag."""

    sbsys_case_id: str = Field(min_length=1, max_length=100)


class RunCasePublic(SQLModel):
    """En kørsels kobling til en SBSYS-sag."""

    run_id: int
    sbsys_case_id: str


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


class SbsysAccessCreate(SQLModel):
    """Body til at give en bruger adgang til en sag i mock-tabellen."""

    az_ident: str = Field(min_length=1, max_length=50)
    sbsys_case_id: str = Field(min_length=1, max_length=100)


class SbsysAccessPublic(SQLModel):
    """En række i mock-tabellen for SBSYS-adgang."""

    az_ident: str
    sbsys_case_id: str


class ParticipantStepAccess(SQLModel):
    """Et step, brugeren er tildelt som deltager, og hvad deltagerrækken tillader."""

    step_id: int | None = Field(description="None = deltager på hele kørslen")
    access: ParticipantAccess


class RunAccessInfo(SQLModel):
    """Hvorfor den kaldende bruger kan se kørslen."""

    sources: list[AccessSource] = Field(
        default_factory=list, description="Adgangsveje: sbsys og/eller participant"
    )
    participant: list[ParticipantStepAccess] = Field(
        default_factory=list, description="Aktive deltagerrækker for brugeren på kørslen"
    )


class UserAccessSummary(SQLModel):
    """Overblik over, hvad et az-ident giver adgang til."""

    az_ident: str
    sbsys_case_ids: list[str]
    participant_run_ids: list[int]
    accessible_run_count: int


class ProcessRunCreateV2(ProcessRunCreate):
    """Opret en kørsel og knyt den eventuelt til en SBSYS-sag i samme kald."""

    sbsys_case_id: str | None = Field(default=None, max_length=100)


class ProcessRunListItemV2(ProcessRunListItem):
    """Overbliksrække med SBSYS-sag og den kaldende brugers adgangsveje."""

    sbsys_case_id: str | None = None
    access: RunAccessInfo = Field(default_factory=RunAccessInfo)


class ProcessRunDetailV2(ProcessRunPublic):
    """En kørsel med steps, SBSYS-sag og den kaldende brugers adgangsveje."""

    sbsys_case_id: str | None = None
    access: RunAccessInfo = Field(default_factory=RunAccessInfo)
