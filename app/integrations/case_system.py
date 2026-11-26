"""Sagssystemer bag sagssiden i API v2 (kontraktens afsnit 5).

Hvert sagssystem har en ``CaseResolver``, der oversætter en reference fra URL'en til
sagens nøgle (``case_id``), og en ``CaseSystemClient``, der henter sagsdata og adgang.

I første del svarer SBSYS-klienten med testdata fra tabellen ``mock_case_system_case``
(``TestDataCaseSystemClient``), som demo-seedet fylder.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from sqlmodel import Session, select

from app.core.config import settings
from app.models import MockCaseSystemCase, normalize_az_ident
from app.models.access import json_list


@dataclass(frozen=True)
class CaseData:
    case_id: str
    case_number: str | None
    enhed: str | None
    title: str | None = None


class CaseSystemError(Exception):
    """Sagssystemet svarede ikke eller svarede med en fejl (giver 502)."""


class CaseNotFound(Exception):
    """Sagssystemet kender ikke sagen (giver 404)."""


class CaseSystemClient(ABC):
    """Adgang til ét sagssystem."""

    @abstractmethod
    def get_case(self, case_id: str) -> CaseData:
        """Sagsdata. Raises CaseNotFound, CaseSystemError."""

    @abstractmethod
    def find_case_id(self, case_number: str) -> str:
        """Sagens nøgle ud fra sagsnummeret. Raises CaseNotFound, CaseSystemError."""

    @abstractmethod
    def get_access(self, case_id: str) -> list[str]:
        """az-idents (små bogstaver) med adgang til sagen. Raises CaseNotFound, CaseSystemError."""


class TestDataCaseSystemClient(CaseSystemClient):
    """Sagssystem-klient, der læser testdata fra ``mock_case_system_case``."""

    __test__ = False  # ikke en pytest-klasse

    def __init__(self, db: Session, case_system: str):
        self.db = db
        self.case_system = case_system

    def _row(self, case_id: str) -> MockCaseSystemCase:
        row = self.db.get(MockCaseSystemCase, (self.case_system, case_id))
        if row is None:
            raise CaseNotFound(case_id)
        return row

    def get_case(self, case_id: str) -> CaseData:
        row = self._row(case_id)
        return CaseData(row.case_id, row.case_number, row.enhed, row.title)

    def find_case_id(self, case_number: str) -> str:
        row = self.db.exec(
            select(MockCaseSystemCase).where(
                MockCaseSystemCase.case_system == self.case_system,
                MockCaseSystemCase.case_number == case_number,
            )
        ).first()
        if row is None:
            raise CaseNotFound(case_number)
        return row.case_id

    def get_access(self, case_id: str) -> list[str]:
        return sorted({normalize_az_ident(az) for az in json_list(self._row(case_id).access)})


class CaseResolver(ABC):
    """Oversætter ``case_ref`` fra URL'en til sagens nøgle."""

    @abstractmethod
    def resolve(self, case_ref: str, client: CaseSystemClient) -> str:
        """Raises CaseNotFound, CaseSystemError, ValueError (ugyldig reference)."""


class SbsysCaseResolver(CaseResolver):
    """SBSYS: ``sag_id`` = referencen er sagens id; ``sagsnummer`` = slå id'et op."""

    def __init__(self, kind: str):
        if kind not in ("sag_id", "sagsnummer"):
            raise ValueError("SBSYS_CASE_REF_KIND must be 'sag_id' or 'sagsnummer'")
        self.kind = kind

    def resolve(self, case_ref: str, client: CaseSystemClient) -> str:
        ref = case_ref.strip()
        if not ref or len(ref) > 100:
            raise ValueError("Invalid case reference")
        if self.kind == "sag_id":
            return ref
        return client.find_case_id(ref)


@dataclass
class CaseSystem:
    name: str
    resolver: CaseResolver
    client: CaseSystemClient


def get_case_system(name: str, db: Session) -> CaseSystem | None:
    """Sagssystemet med navnet ``name``, eller None hvis det er ukendt."""
    if name == "sbsys":
        if settings.SBSYS_CLIENT != "testdata":
            raise CaseSystemError(f"Unknown SBSYS_CLIENT '{settings.SBSYS_CLIENT}'")
        return CaseSystem(
            name="sbsys",
            resolver=SbsysCaseResolver(settings.SBSYS_CASE_REF_KIND),
            client=TestDataCaseSystemClient(db, "sbsys"),
        )
    return None
