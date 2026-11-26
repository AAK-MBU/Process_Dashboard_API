"""Adgangsstyring for API v2: hvilke kørsler og sager et az-ident kan se.

En kørsel er synlig for et az-ident, når mindst én af disse gælder:

- ``case_access`` har en række med kørslens ``(case_system, case_id)`` og az-identet
- az-identet står som aktiv deltager på kørslen i ``process_run_participant``

Begge betingelser er EXISTS-subqueries på ``process_run``, så filteret ligger i samme
forespørgsel som kørslerne, og sidevisning og total kun tæller tilladte kørsler.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.exceptions import ResourceNotFoundError, RunNotFoundError
from app.models import (
    AccessSource,
    CaseAccess,
    ParticipantCreate,
    ProcessRun,
    ProcessRunParticipant,
    ProcessStep,
    normalize_az_ident,
)
from app.models.v2 import CaseRef, RunAccess, UserAccessSummary


def naive_utc(value: datetime | None) -> datetime | None:
    """Konvertér et tidspunkt til naiv UTC, som databasen gemmer tider i."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class RunAccessService:
    """Opslag i adgangstabellerne og vedligeholdelse af dem."""

    def __init__(self, db: Session):
        self.db = db

    # --- Opslag ---------------------------------------------------------------

    @staticmethod
    def _active_participant(az_ident: str, now: datetime):
        """Betingelser for en aktiv deltagerrække for az-identet."""
        return and_(
            ProcessRunParticipant.az_ident == az_ident,
            or_(
                ProcessRunParticipant.valid_from.is_(None),
                ProcessRunParticipant.valid_from <= now,
            ),
            or_(
                ProcessRunParticipant.valid_to.is_(None),
                ProcessRunParticipant.valid_to > now,
            ),
        )

    @staticmethod
    def case_access_clause(az_ident: str, case_system, case_id):
        """EXISTS: az-identet har adgang til sagen (kolonner eller værdier)."""
        return (
            select(CaseAccess.az_ident)
            .where(
                CaseAccess.case_system == case_system,
                CaseAccess.case_id == case_id,
                CaseAccess.az_ident == az_ident,
            )
            .exists()
        )

    def participant_clause(self, az_ident: str, now: datetime | None = None):
        """EXISTS: az-identet er aktiv deltager på ``process_run``."""
        return (
            select(ProcessRunParticipant.id)
            .where(
                ProcessRunParticipant.run_id == ProcessRun.id,
                self._active_participant(az_ident, now or _now()),
            )
            .exists()
        )

    def accessible_clause(self, az_ident: str, now: datetime | None = None):
        """WHERE-betingelse på ``ProcessRun``: sagsadgang ELLER aktiv deltager."""
        via_case = self.case_access_clause(az_ident, ProcessRun.case_system, ProcessRun.case_id)
        return or_(via_case, self.participant_clause(az_ident, now))

    def filter_statement(self, statement, az_ident: str):
        """Begræns en ``select(ProcessRun)`` til de kørsler, az-identet kan se."""
        return statement.where(self.accessible_clause(az_ident))

    def can_access(self, run_id: int, az_ident: str) -> bool:
        """Om az-identet kan se kørslen (soft-slettede kørsler tæller ikke)."""
        statement = select(ProcessRun.id).where(
            ProcessRun.id == run_id,
            ProcessRun.deleted_at.is_(None),
            self.accessible_clause(az_ident),
        )
        return self.db.exec(statement).first() is not None

    def has_case_access(self, az_ident: str, case_system: str, case_id: str) -> bool:
        """Om az-identet har en række i ``case_access`` for sagen."""
        return self.db.get(CaseAccess, (case_system, case_id, az_ident)) is not None

    def can_see_case(self, az_ident: str, case_system: str, case_id: str) -> bool:
        """Sagsadgang, eller aktiv deltager på en (ikke slettet) kørsel på sagen."""
        if self.has_case_access(az_ident, case_system, case_id):
            return True
        statement = select(ProcessRun.id).where(
            ProcessRun.case_system == case_system,
            ProcessRun.case_id == case_id,
            ProcessRun.deleted_at.is_(None),
            self.participant_clause(az_ident),
        )
        return self.db.exec(statement).first() is not None

    def access_info(self, az_ident: str, runs: Iterable[ProcessRun]) -> dict[int, RunAccess]:
        """Adgangsveje pr. kørsel for az-identet. Kørsler uden adgang får en tom info."""
        runs = list(runs)
        info = {run.id: RunAccess() for run in runs}
        if not runs:
            return info
        ids = [run.id for run in runs]

        case_rows = self.db.exec(
            select(ProcessRun.id)
            .join(
                CaseAccess,
                and_(
                    CaseAccess.case_system == ProcessRun.case_system,
                    CaseAccess.case_id == ProcessRun.case_id,
                ),
            )
            .where(ProcessRun.id.in_(ids), CaseAccess.az_ident == az_ident)
        ).all()
        for run_id in set(case_rows):
            info[run_id].sources.append(AccessSource.CASE)

        participant_runs = self.db.exec(
            select(ProcessRunParticipant.run_id)
            .where(
                ProcessRunParticipant.run_id.in_(ids),
                self._active_participant(az_ident, _now()),
            )
            .distinct()
        ).all()
        for run_id in participant_runs:
            info[run_id].sources.append(AccessSource.PARTICIPANT)
        return info

    def summary(self, az_ident: str) -> UserAccessSummary:
        """Hvad az-identet har adgang til: sager, deltagerkørsler og antal synlige kørsler."""
        cases = self.db.exec(
            select(CaseAccess.case_system, CaseAccess.case_id)
            .where(CaseAccess.az_ident == az_ident)
            .order_by(CaseAccess.case_system, CaseAccess.case_id)
        ).all()
        participant_runs = self.db.exec(
            select(ProcessRunParticipant.run_id)
            .where(self._active_participant(az_ident, _now()))
            .distinct()
            .order_by(ProcessRunParticipant.run_id)
        ).all()
        visible = self.db.exec(
            select(func.count(ProcessRun.id)).where(
                ProcessRun.deleted_at.is_(None), self.accessible_clause(az_ident)
            )
        ).one()
        return UserAccessSummary(
            az_ident=az_ident,
            cases=[CaseRef(case_system=s, case_id=c) for s, c in cases],
            participant_runs=list(participant_runs),
            visible_run_count=int(visible),
        )

    # --- Vedligeholdelse -------------------------------------------------------

    def store_case_access(self, case_system: str, case_id: str, az_idents: Iterable[str]) -> None:
        """Gem adgangsrækker for sagen. Eksisterende rækker bevares (idempotent)."""
        wanted = {normalize_az_ident(az) for az in az_idents}
        existing = set(
            self.db.exec(
                select(CaseAccess.az_ident).where(
                    CaseAccess.case_system == case_system, CaseAccess.case_id == case_id
                )
            ).all()
        )
        missing = wanted - existing
        if not missing:
            return
        for az in sorted(missing):
            self.db.add(CaseAccess(case_system=case_system, case_id=case_id, az_ident=az))
        try:
            self.db.commit()
        except IntegrityError:
            # En samtidig forespørgsel nåede at gemme de samme rækker.
            self.db.rollback()

    def _get_run(self, run_id: int) -> ProcessRun:
        run = self.db.get(ProcessRun, run_id)
        if not run or run.deleted_at is not None:
            raise RunNotFoundError(run_id)
        return run

    def get_case(self, run_id: int) -> tuple[str, str]:
        """Kørslens sag.

        Raises:
            ResourceNotFoundError: Hvis kørslen ikke findes eller ikke har en sag
        """
        run = self._get_run(run_id)
        if not run.case_system or not run.case_id:
            raise ResourceNotFoundError("Run case link", run_id)
        return run.case_system, run.case_id

    def set_case(self, run_id: int, case_system: str, case_id: str) -> tuple[str, str]:
        """Sæt kørslens sag. En eksisterende sag overskrives."""
        run = self._get_run(run_id)
        system, key = case_system.strip(), case_id.strip()
        if not system or not key:
            raise ValueError("case_system and case_id cannot be empty")
        run.case_system, run.case_id = system, key
        self.db.add(run)
        self.db.commit()
        return system, key

    def clear_case(self, run_id: int) -> None:
        """Fjern kørslens sag.

        Raises:
            ResourceNotFoundError: Hvis kørslen ikke findes eller ikke har en sag
        """
        self.get_case(run_id)
        run = self._get_run(run_id)
        run.case_system = None
        run.case_id = None
        self.db.add(run)
        self.db.commit()

    def list_participants(self, run_id: int) -> list[ProcessRunParticipant]:
        """Alle deltagerrækker på kørslen, også udløbne."""
        self._get_run(run_id)
        return list(
            self.db.exec(
                select(ProcessRunParticipant)
                .where(ProcessRunParticipant.run_id == run_id)
                .order_by(ProcessRunParticipant.id)
            ).all()
        )

    def add_participant(self, run_id: int, data: ParticipantCreate) -> ProcessRunParticipant:
        """Tilknyt en person til kørslen eller et step i den.

        Raises:
            RunNotFoundError: Hvis kørslen ikke findes
            ValueError: Ved ugyldigt az-ident, et step fra en anden proces eller en
                periode, hvor valid_to ikke ligger efter valid_from
        """
        run = self._get_run(run_id)
        if data.step_id is not None:
            step = self.db.get(ProcessStep, data.step_id)
            if not step or step.process_id != run.process_id:
                raise ValueError(f"Step {data.step_id} does not belong to the run's process")
        valid_from = naive_utc(data.valid_from)
        valid_to = naive_utc(data.valid_to)
        if valid_from and valid_to and valid_to <= valid_from:
            raise ValueError("valid_to must be after valid_from")
        row = ProcessRunParticipant(
            run_id=run_id,
            az_ident=normalize_az_ident(data.az_ident),
            step_id=data.step_id,
            access=data.access,
            valid_from=valid_from,
            valid_to=valid_to,
            created_by=data.created_by,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def remove_participant(self, run_id: int, participant_id: int) -> None:
        """Slet en deltagerrække."""
        row = self.db.get(ProcessRunParticipant, participant_id)
        if not row or row.run_id != run_id:
            raise ResourceNotFoundError("Participant", participant_id)
        self.db.delete(row)
        self.db.commit()

    def list_case_access(
        self, az_ident: str | None = None, case_system: str | None = None
    ) -> list[CaseAccess]:
        """Rækker i ``case_access``, eventuelt kun for ét az-ident og/eller sagssystem."""
        statement = select(CaseAccess)
        if az_ident:
            statement = statement.where(CaseAccess.az_ident == normalize_az_ident(az_ident))
        if case_system:
            statement = statement.where(CaseAccess.case_system == case_system)
        statement = statement.order_by(
            CaseAccess.az_ident, CaseAccess.case_system, CaseAccess.case_id
        )
        return list(self.db.exec(statement).all())

    def add_case_access(self, case_system: str, case_id: str, az_ident: str) -> CaseAccess:
        """Giv az-identet adgang til sagen. Findes rækken, returneres den uændret."""
        key = (case_system.strip(), case_id.strip(), normalize_az_ident(az_ident))
        if not key[0] or not key[1]:
            raise ValueError("case_system and case_id cannot be empty")
        row = self.db.get(CaseAccess, key)
        if row:
            return row
        row = CaseAccess(case_system=key[0], case_id=key[1], az_ident=key[2])
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def remove_case_access(self, case_system: str, case_id: str, az_ident: str) -> None:
        """Fjern az-identets adgang til sagen."""
        key = (case_system.strip(), case_id.strip(), normalize_az_ident(az_ident))
        row = self.db.get(CaseAccess, key)
        if not row:
            raise ResourceNotFoundError("Case access", "/".join(key))
        self.db.delete(row)
        self.db.commit()
