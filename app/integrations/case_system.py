"""Sagssystemer bag sagssiden i API v2 (kontraktens afsnit 5).

Hvert sagssystem har en ``CaseResolver``, der oversætter en reference fra URL'en til
sagens nøgle (``case_id``), og en ``CaseSystemClient``, der henter sagsdata og sagens
principaler: sagsbehandleren og personerne i sagens sikkerhedssæt (az-idents) og
sikkerhedsgrupperne i sættet (gruppenøgler).

``SBSYS_CLIENT`` vælger SBSYS-klienten: ``sbsys`` taler med SBSYS gennem teamets fælles
klient (``app.integrations.sbsys``), ``testdata`` svarer fra tabellen
``mock_case_system_case`` (``TestDataCaseSystemClient``), som demo-seedet fylder.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from sqlmodel import Session, select

from app.core.config import settings
from app.models import MockCaseSystemCase, normalize_az_ident, normalize_group_key
from app.models.access import json_list


@dataclass(frozen=True)
class CaseData:
    case_id: str
    case_number: str | None
    enhed: str | None
    title: str | None = None
    navn: str | None = None


@dataclass(frozen=True)
class CaseDocument:
    """Et dokument på sagen. ``date`` er en dato (ÅÅÅÅ-MM-DD)."""

    id: str
    title: str
    date: str | None = None


@dataclass(frozen=True)
class CasePrincipals:
    """Sagens principaler i sagssystemet."""

    users: frozenset[str]
    groups: frozenset[str]


class CaseSystemError(Exception):
    """Sagssystemet svarede ikke eller svarede med en fejl (giver 502)."""


class CaseNotFound(Exception):
    """Sagssystemet kender ikke sagen (giver 404)."""


class DocumentsUnavailable(Exception):
    """Sagssystemets klient kan endnu ikke liste dokumenter (giver 501)."""


class CaseSystemClient(ABC):
    """Adgang til ét sagssystem."""

    @abstractmethod
    def get_case(self, case_id: str) -> CaseData:
        """Sagsdata. Raises CaseNotFound, CaseSystemError."""

    @abstractmethod
    def find_case_id(self, case_number: str) -> str:
        """Sagens nøgle ud fra sagsnummeret. Raises CaseNotFound, CaseSystemError."""

    @abstractmethod
    def get_principals(self, case_id: str) -> CasePrincipals:
        """Sagsbehandler og personer (az-idents, små bogstaver) og sikkerhedsgrupper på sagen.

        Raises CaseNotFound, CaseSystemError.
        """

    def list_documents(self, case_id: str) -> list[CaseDocument]:
        """Dokumenterne på sagen. Raises DocumentsUnavailable, CaseNotFound, CaseSystemError."""
        raise DocumentsUnavailable()


# Eksempeldokumenter for testdata. SBSYS-klienten lister endnu ikke dokumenter.
_SAMPLE_DOCUMENTS = (
    ("Henvisning til sprogvurdering", "2026-11-28"),
    ("Sprogscreening, 2. klasse", "2026-11-21"),
    ("Referat af forældresamtale", "2026-11-12"),
    ("Statusbeskrivelse fra klasselærer", "2026-11-03"),
    ("Samtykkeerklæring fra forældre", "2026-10-22"),
    ("Elevplan 2026/27", "2026-09-30"),
    ("Mail fra PPR om tidligere forløb", "2026-08-18"),
)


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
        return CaseData(row.case_id, row.case_number, row.enhed, row.title, row.navn)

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

    def get_principals(self, case_id: str) -> CasePrincipals:
        row = self._row(case_id)
        return CasePrincipals(
            users=frozenset(normalize_az_ident(az) for az in json_list(row.access)),
            groups=frozenset(normalize_group_key(g) for g in json_list(row.groups)),
        )

    def list_documents(self, case_id: str) -> list[CaseDocument]:
        """Faste eksempeldokumenter med id'er, der er unikke for sagen."""
        self._row(case_id)
        return [
            CaseDocument(id=f"{case_id}-D{i + 1}", title=title, date=day)
            for i, (title, day) in enumerate(_SAMPLE_DOCUMENTS)
        ]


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
        client: CaseSystemClient
        if settings.SBSYS_CLIENT == "testdata":
            client = TestDataCaseSystemClient(db, "sbsys")
        elif settings.SBSYS_CLIENT == "sbsys":
            from app.integrations.sbsys import SbsysCaseSystemClient

            try:
                client = SbsysCaseSystemClient()
            except Exception as e:  # ufuldstændig SBSYS-opsætning
                raise CaseSystemError(f"SBSYS client not configured: {type(e).__name__}") from e
        else:
            raise CaseSystemError(f"Unknown SBSYS_CLIENT '{settings.SBSYS_CLIENT}'")
        return CaseSystem(
            name="sbsys",
            resolver=SbsysCaseResolver(settings.SBSYS_CASE_REF_KIND),
            client=client,
        )
    return None
