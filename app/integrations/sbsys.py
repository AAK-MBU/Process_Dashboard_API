"""SBSYS gennem teamets fælles klient ``api-sbsys-client`` (``sbsys``).

Klienten bygges fra ``SBSYS_*``-miljøvariablerne (``SbsysClient.from_env``): base-URL,
token-endpoint, servicekonto og ``SBSYS_VERIFY``. Én klient pr. proces; den er
trådsikker og holder selv token og forbindelser.

Herfra kommer:

- sagens data og principaler (``SbsysCaseSystemClient``): sagsbehandleren
  (``Behandler``) og personerne og sikkerhedsgrupperne i sagens sikkerhedssæt
- brugerens sikkerhedsgrupper (``SbsysGroupDirectory``) fra
  ``GET /api/bruger/information?logonid=``

SBSYS' ``LogonId`` er az-identet med små bogstaver uden domæne; klientens
``normaliser_logon`` fjerner domæne og mailsuffiks. Gruppernes nøgle er SBSYS'
heltals-id som tekst, både på sagen og hos brugeren.

Sagen hentes som SBSYS' rå svar (``request``), fordi klientens ``Sag``-model i v0.5.0
afviser sager, hvor ``PrimaryPart`` har ``PartId`` i stedet for ``Id``. Sekundære
sagsbehandlere giver ikke adgang i SBSYS og hentes ikke.
"""

import logging
from functools import lru_cache
from typing import Any

from sbsys import SbsysClient
from sbsys.errors import SbsysError, SbsysNotFoundError
from sbsys.resources._base import normaliser_logon

from app.integrations.case_system import (
    CaseData,
    CaseNotFound,
    CasePrincipals,
    CaseSystemClient,
    CaseSystemError,
)
from app.integrations.group_directory import GroupDirectory, GroupDirectoryError
from app.models import normalize_az_ident

logger = logging.getLogger(__name__)

_SEARCH_LIMIT = 5


@lru_cache(maxsize=1)
def get_sbsys_client() -> SbsysClient:
    """Den fælles SBSYS-klient for processen (bygget fra ``SBSYS_*``)."""
    return SbsysClient.from_env()


def _sag_id(case_id: str) -> int:
    """SBSYS' sags-id som heltal. Raises CaseNotFound for andet end et positivt heltal."""
    try:
        value = int(str(case_id).strip())
    except ValueError as e:
        raise CaseNotFound(case_id) from e
    if value <= 0:
        raise CaseNotFound(case_id)
    return value


def _az(logon: Any) -> str | None:
    """az-ident fra et SBSYS-``LogonId``, eller None, hvis det ikke ligner et az-ident."""
    try:
        return normalize_az_ident(normaliser_logon(str(logon or "")))
    except ValueError:
        return None


def _group_key(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _part_name(part: Any) -> str | None:
    """Navnet på sagens primære part (``PrimaryPart.Navn``)."""
    name = part.get("Navn") if isinstance(part, dict) else None
    return str(name).strip()[:255] or None if name else None


class SbsysCaseSystemClient(CaseSystemClient):
    """Sagssystem-klient mod SBSYS."""

    def __init__(self, client: SbsysClient | None = None):
        self.client = client or get_sbsys_client()

    def _raw_case(self, case_id: str) -> dict[str, Any]:
        sag_id = _sag_id(case_id)
        try:
            data = self.client.request("GET", f"/api/sag/{sag_id}")
        except SbsysNotFoundError as e:
            raise CaseNotFound(case_id) from e
        except SbsysError as e:
            raise CaseSystemError(f"SBSYS: {type(e).__name__}") from e
        if not isinstance(data, dict) or data.get("Id") is None:
            raise CaseNotFound(case_id)
        return data

    def get_case(self, case_id: str) -> CaseData:
        raw = self._raw_case(case_id)
        sted = raw.get("Ansaettelsessted") or {}
        return CaseData(
            case_id=str(raw["Id"]),
            case_number=raw.get("Nummer") or None,
            enhed=(sted.get("Navn") or None) if isinstance(sted, dict) else None,
            title=raw.get("SagsTitel") or None,
            navn=_part_name(raw.get("PrimaryPart")),
        )

    def find_case_id(self, case_number: str) -> str:
        number = case_number.strip()
        try:
            data = self.client.request(
                "POST",
                "/api/sag/search",
                json={"SagsNummer": number, "Limit": _SEARCH_LIMIT, "Skip": 0},
            )
        except SbsysError as e:
            raise CaseSystemError(f"SBSYS: {type(e).__name__}") from e
        rows = (data or {}).get("Results") or [] if isinstance(data, dict) else []
        matches = {str(r["Id"]) for r in rows if r.get("Nummer") == number and r.get("Id")}
        if len(matches) != 1:
            # Intet eller flere præcise match: gæt ikke.
            raise CaseNotFound(case_number)
        return matches.pop()

    def get_principals(self, case_id: str) -> CasePrincipals:
        raw = self._raw_case(case_id)
        users: set[str] = set()
        groups: set[str] = set()
        behandler = raw.get("Behandler")
        if isinstance(behandler, dict) and (az := _az(behandler.get("LogonId"))):
            users.add(az)
        try:
            access_list = self.client.sager.hent_adgangsliste(_sag_id(case_id))
        except SbsysNotFoundError as e:
            raise CaseNotFound(case_id) from e
        except SbsysError as e:
            raise CaseSystemError(f"SBSYS: {type(e).__name__}") from e
        for person in access_list.get("Brugere") or []:
            if isinstance(person, dict) and (az := _az(person.get("LogonId"))):
                users.add(az)
        for group in access_list.get("Sikkerhedsgrupper") or []:
            if isinstance(group, dict) and (key := _group_key(group.get("Id"))):
                groups.add(key)
        return CasePrincipals(users=frozenset(users), groups=frozenset(groups))


class SbsysGroupDirectory(GroupDirectory):
    """Brugerens sikkerhedsgrupper fra SBSYS (``GET /api/bruger/information``).

    En bruger, SBSYS ikke kender, eller som ikke er aktiv, har ingen grupper.
    """

    def __init__(self, client: SbsysClient | None = None):
        self.client = client or get_sbsys_client()

    def get_groups(self, az_ident: str) -> list[str]:
        try:
            info = self.client.request(
                "GET", "/api/bruger/information", params={"logonid": az_ident}
            )
        except SbsysNotFoundError:
            return []
        except SbsysError as e:
            raise GroupDirectoryError(f"SBSYS: {type(e).__name__}") from e
        if not isinstance(info, dict) or info.get("ErAktiv") is False:
            return []
        if _az(info.get("LogonId")) not in (None, az_ident):
            logger.warning("SBSYS returned another user for the group lookup; no groups used")
            return []
        return sorted(
            {key for g in info.get("SikkerhedsgruppeIds") or [] if (key := _group_key(g))}
        )
