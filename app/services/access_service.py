"""Adgangsstyring for API v2: hvilke kørsler et az-ident kan se.

En kørsel er synlig for et az-ident, når mindst én af disse gælder:

- kørslen er knyttet til en SBSYS-sag (``process_run_case``), og az-identet har adgang
  til sagen i ``mock_sbsys_case_access``
- az-identet står som aktiv deltager på kørslen i ``process_run_participant``

Begge betingelser er EXISTS-subqueries på ``process_run.id``, så filteret ligger i
samme forespørgsel som kørslerne, og sidevisning og total kun tæller tilladte kørsler.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from app.core.exceptions import ResourceNotFoundError, RunNotFoundError
from app.models import (
    AccessSource,
    ParticipantCreate,
    ParticipantStepAccess,
    ProcessRun,
    ProcessRunCase,
    ProcessRunParticipant,
    ProcessStep,
    RunAccessInfo,
    SbsysCaseAccessMock,
    UserAccessSummary,
    normalize_az_ident,
)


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

    def accessible_clause(self, az_ident: str, now: datetime | None = None):
        """WHERE-betingelse på ``ProcessRun``: SBSYS-adgang ELLER aktiv deltager."""
        now = now or _now()
        via_sbsys = (
            select(ProcessRunCase.run_id)
            .join(
                SbsysCaseAccessMock,
                SbsysCaseAccessMock.sbsys_case_id == ProcessRunCase.sbsys_case_id,
            )
            .where(
                ProcessRunCase.run_id == ProcessRun.id,
                SbsysCaseAccessMock.az_ident == az_ident,
            )
            .exists()
        )
        via_participant = (
            select(ProcessRunParticipant.id)
            .where(
                ProcessRunParticipant.run_id == ProcessRun.id,
                self._active_participant(az_ident, now),
            )
            .exists()
        )
        return or_(via_sbsys, via_participant)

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

    def case_ids(self, run_ids: Iterable[int]) -> dict[int, str]:
        """SBSYS-sagsid pr. kørsel for de kørsler, der har et."""
        ids = list(run_ids)
        if not ids:
            return {}
        rows = self.db.exec(select(ProcessRunCase).where(ProcessRunCase.run_id.in_(ids))).all()
        return {row.run_id: row.sbsys_case_id for row in rows}

    def access_info(self, az_ident: str, run_ids: Iterable[int]) -> dict[int, RunAccessInfo]:
        """Adgangsveje pr. kørsel for az-identet. Kørsler uden adgang får en tom info."""
        ids = list(run_ids)
        info = {run_id: RunAccessInfo() for run_id in ids}
        if not ids:
            return info

        sbsys_runs = self.db.exec(
            select(ProcessRunCase.run_id)
            .join(
                SbsysCaseAccessMock,
                SbsysCaseAccessMock.sbsys_case_id == ProcessRunCase.sbsys_case_id,
            )
            .where(ProcessRunCase.run_id.in_(ids), SbsysCaseAccessMock.az_ident == az_ident)
        ).all()
        for run_id in sbsys_runs:
            info[run_id].sources.append(AccessSource.SBSYS)

        participants = self.db.exec(
            select(ProcessRunParticipant)
            .where(
                ProcessRunParticipant.run_id.in_(ids),
                self._active_participant(az_ident, _now()),
            )
            .order_by(ProcessRunParticipant.id)
        ).all()
        for row in participants:
            entry = info[row.run_id]
            if AccessSource.PARTICIPANT not in entry.sources:
                entry.sources.append(AccessSource.PARTICIPANT)
            entry.participant.append(ParticipantStepAccess(step_id=row.step_id, access=row.access))
        return info

    def summary(self, az_ident: str) -> UserAccessSummary:
        """Hvad az-identet har adgang til: sager, deltagerkørsler og antal synlige kørsler."""
        case_ids = self.db.exec(
            select(SbsysCaseAccessMock.sbsys_case_id)
            .where(SbsysCaseAccessMock.az_ident == az_ident)
            .order_by(SbsysCaseAccessMock.sbsys_case_id)
        ).all()
        participant_runs = self.db.exec(
            select(ProcessRunParticipant.run_id)
            .where(self._active_participant(az_ident, _now()))
            .distinct()
            .order_by(ProcessRunParticipant.run_id)
        ).all()
        visible = self.db.exec(
            select(ProcessRun.id).where(
                ProcessRun.deleted_at.is_(None), self.accessible_clause(az_ident)
            )
        ).all()
        return UserAccessSummary(
            az_ident=az_ident,
            sbsys_case_ids=list(case_ids),
            participant_run_ids=list(participant_runs),
            accessible_run_count=len(visible),
        )

    # --- Vedligeholdelse (admin) -----------------------------------------------

    def _get_run(self, run_id: int) -> ProcessRun:
        run = self.db.get(ProcessRun, run_id)
        if not run or run.deleted_at is not None:
            raise RunNotFoundError(run_id)
        return run

    def get_case(self, run_id: int) -> ProcessRunCase:
        """Kørslens sagskobling.

        Raises:
            ResourceNotFoundError: Hvis kørslen ikke findes eller ikke er knyttet til en sag
        """
        self._get_run(run_id)
        link = self.db.get(ProcessRunCase, run_id)
        if not link:
            raise ResourceNotFoundError("Run case link", run_id)
        return link

    def set_case(self, run_id: int, sbsys_case_id: str) -> ProcessRunCase:
        """Knyt kørslen til en SBSYS-sag. En eksisterende kobling overskrives."""
        self._get_run(run_id)
        case_id = sbsys_case_id.strip()
        if not case_id:
            raise ValueError("sbsys_case_id cannot be empty")
        link = self.db.get(ProcessRunCase, run_id)
        if link:
            link.sbsys_case_id = case_id
        else:
            link = ProcessRunCase(run_id=run_id, sbsys_case_id=case_id)
        self.db.add(link)
        self.db.commit()
        self.db.refresh(link)
        return link

    def clear_case(self, run_id: int) -> None:
        """Fjern kørslens sagskobling."""
        link = self.get_case(run_id)
        self.db.delete(link)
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

    def list_mock_access(self, az_ident: str | None = None) -> list[SbsysCaseAccessMock]:
        """Rækker i mock-tabellen, eventuelt kun for ét az-ident."""
        statement = select(SbsysCaseAccessMock)
        if az_ident:
            statement = statement.where(
                SbsysCaseAccessMock.az_ident == normalize_az_ident(az_ident)
            )
        statement = statement.order_by(
            SbsysCaseAccessMock.az_ident, SbsysCaseAccessMock.sbsys_case_id
        )
        return list(self.db.exec(statement).all())

    def add_mock_access(self, az_ident: str, sbsys_case_id: str) -> SbsysCaseAccessMock:
        """Giv az-identet adgang til sagen. Findes rækken, returneres den uændret."""
        key = (normalize_az_ident(az_ident), sbsys_case_id.strip())
        if not key[1]:
            raise ValueError("sbsys_case_id cannot be empty")
        row = self.db.get(SbsysCaseAccessMock, key)
        if row:
            return row
        row = SbsysCaseAccessMock(az_ident=key[0], sbsys_case_id=key[1])
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def remove_mock_access(self, az_ident: str, sbsys_case_id: str) -> None:
        """Fjern az-identets adgang til sagen."""
        key = (normalize_az_ident(az_ident), sbsys_case_id.strip())
        row = self.db.get(SbsysCaseAccessMock, key)
        if not row:
            raise ResourceNotFoundError("SBSYS access", f"{key[0]}/{key[1]}")
        self.db.delete(row)
        self.db.commit()
