"""Adgangsstyring for API v2: hvilke kørsler og sager et az-ident kan se.

Brugerens principaler er az-identet og de sikkerhedsgrupper, brugeren er medlem af
(``GroupService``). En kørsel er synlig, når mindst én af disse gælder:

- ``case_principal`` har en af brugerens principaler på kørslens ``(case_system, case_id)``
- en af brugerens principaler står som aktiv deltager på kørslen i
  ``process_run_participant``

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
    CasePrincipal,
    ParticipantAccess,
    ParticipantCreate,
    PrincipalType,
    ProcessRun,
    ProcessRunParticipant,
    ProcessStep,
    normalize_principal,
)
from app.models.v2 import CaseRef, RunAccess, UserAccessSummary
from app.services.group_service import GroupService, UserPrincipals


def naive_utc(value: datetime | None) -> datetime | None:
    """Konvertér et tidspunkt til naiv UTC, som databasen gemmer tider i."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def principal_match(type_column, principal_column, principals: UserPrincipals):
    """Betingelse: rækkens principal er brugerens az-ident eller en af brugerens grupper."""
    conditions = [and_(type_column == PrincipalType.USER, principal_column == principals.az_ident)]
    if principals.groups:
        conditions.append(
            and_(type_column == PrincipalType.GROUP, principal_column.in_(principals.groups))
        )
    return or_(*conditions)


class RunAccessService:
    """Opslag i adgangstabellerne og vedligeholdelse af dem."""

    def __init__(self, db: Session):
        self.db = db
        self.groups = GroupService(db)

    def principals(self, az_ident: str) -> UserPrincipals:
        """Brugerens principaler (az-ident og sikkerhedsgrupper)."""
        return self.groups.principals(az_ident)

    # --- Opslag ---------------------------------------------------------------

    def _active_participant(self, az_ident: str, now: datetime):
        """Betingelser for en aktiv deltagerrække for en af brugerens principaler."""
        return and_(
            principal_match(
                ProcessRunParticipant.principal_type,
                ProcessRunParticipant.principal,
                self.principals(az_ident),
            ),
            or_(
                ProcessRunParticipant.valid_from.is_(None),
                ProcessRunParticipant.valid_from <= now,
            ),
            or_(
                ProcessRunParticipant.valid_to.is_(None),
                ProcessRunParticipant.valid_to > now,
            ),
        )

    def _case_principal_match(self, az_ident: str):
        return principal_match(
            CasePrincipal.principal_type, CasePrincipal.principal, self.principals(az_ident)
        )

    def case_access_clause(self, az_ident: str, case_system, case_id):
        """EXISTS: en af brugerens principaler står på sagen (kolonner eller værdier)."""
        return (
            select(CasePrincipal.principal)
            .where(
                CasePrincipal.case_system == case_system,
                CasePrincipal.case_id == case_id,
                self._case_principal_match(az_ident),
            )
            .exists()
        )

    def participant_clause(self, az_ident: str, now: datetime | None = None):
        """EXISTS: en af brugerens principaler er aktiv deltager på ``process_run``."""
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
        """Om en af brugerens principaler står på sagen i ``case_principal``."""
        statement = select(CasePrincipal.principal).where(
            CasePrincipal.case_system == case_system,
            CasePrincipal.case_id == case_id,
            self._case_principal_match(az_ident),
        )
        return self.db.exec(statement).first() is not None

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

    def may_act_on_step(self, az_ident: str, run_id: int, step_id: int | None) -> bool:
        """Om brugeren må handle på steppet.

        Har steppet aktive deltagere med ``act`` på netop det step (fx tildelt fra
        startformularen), må kun de handle. Ellers må alle, der kan se kørslen.
        """
        if step_id is None:
            return True
        now = _now()
        validity = and_(
            ProcessRunParticipant.run_id == run_id,
            ProcessRunParticipant.step_id == step_id,
            ProcessRunParticipant.access == ParticipantAccess.ACT,
            or_(
                ProcessRunParticipant.valid_from.is_(None),
                ProcessRunParticipant.valid_from <= now,
            ),
            or_(ProcessRunParticipant.valid_to.is_(None), ProcessRunParticipant.valid_to > now),
        )
        assigned = self.db.exec(select(ProcessRunParticipant.id).where(validity)).first()
        if assigned is None:
            return True
        mine = self.db.exec(
            select(ProcessRunParticipant.id).where(
                validity,
                principal_match(
                    ProcessRunParticipant.principal_type,
                    ProcessRunParticipant.principal,
                    self.principals(az_ident),
                ),
            )
        ).first()
        return mine is not None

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
                CasePrincipal,
                and_(
                    CasePrincipal.case_system == ProcessRun.case_system,
                    CasePrincipal.case_id == ProcessRun.case_id,
                ),
            )
            .where(ProcessRun.id.in_(ids), self._case_principal_match(az_ident))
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
        """Hvad az-identet har adgang til: grupper, sager, deltagerkørsler og antal kørsler."""
        cases = self.db.exec(
            select(CasePrincipal.case_system, CasePrincipal.case_id)
            .where(self._case_principal_match(az_ident))
            .distinct()
            .order_by(CasePrincipal.case_system, CasePrincipal.case_id)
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
            groups=list(self.principals(az_ident).groups),
            cases=[CaseRef(case_system=s, case_id=c) for s, c in cases],
            participant_runs=list(participant_runs),
            visible_run_count=int(visible),
        )

    # --- Vedligeholdelse -------------------------------------------------------

    def replace_case_principals(
        self, case_system: str, case_id: str, users: Iterable[str], groups: Iterable[str]
    ) -> None:
        """Gør sagens rækker i ``case_principal`` lig med ``users`` og ``groups``.

        Rækker, der ikke længere står på sagen, slettes, så fjernet adgang slår igennem.
        Ændringerne committes.
        """
        wanted = {(PrincipalType.USER, normalize_principal(PrincipalType.USER, u)) for u in users}
        wanted |= {
            (PrincipalType.GROUP, normalize_principal(PrincipalType.GROUP, g)) for g in groups
        }
        existing = {
            (PrincipalType(row.principal_type), row.principal): row
            for row in self.db.exec(
                select(CasePrincipal).where(
                    CasePrincipal.case_system == case_system, CasePrincipal.case_id == case_id
                )
            ).all()
        }
        for key, row in existing.items():
            if key not in wanted:
                self.db.delete(row)
        for principal_type, principal in sorted(wanted - existing.keys()):
            self.db.add(
                CasePrincipal(
                    case_system=case_system,
                    case_id=case_id,
                    principal_type=principal_type,
                    principal=principal,
                )
            )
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
        """Tilknyt en person eller sikkerhedsgruppe til kørslen eller et step i den.

        Raises:
            RunNotFoundError: Hvis kørslen ikke findes
            ValueError: Ved en ugyldig principal, et step fra en anden proces eller en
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
        principal = normalize_principal(data.principal_type, data.principal)
        row = ProcessRunParticipant(
            run_id=run_id,
            principal_type=data.principal_type,
            principal=principal,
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

    def list_case_principals(
        self,
        case_system: str | None = None,
        case_id: str | None = None,
        principal: str | None = None,
    ) -> list[CasePrincipal]:
        """Rækker i ``case_principal``, eventuelt kun for ét sagssystem, én sag eller én
        principal (az-ident eller gruppenøgle, sammenlignes uden casing for az-idents)."""
        statement = select(CasePrincipal)
        if case_system:
            statement = statement.where(CasePrincipal.case_system == case_system)
        if case_id:
            statement = statement.where(CasePrincipal.case_id == case_id)
        if principal and principal.strip():
            value = principal.strip()
            statement = statement.where(CasePrincipal.principal.in_(sorted({value, value.lower()})))
        statement = statement.order_by(
            CasePrincipal.case_system,
            CasePrincipal.case_id,
            CasePrincipal.principal_type,
            CasePrincipal.principal,
        )
        return list(self.db.exec(statement).all())

    @staticmethod
    def _principal_key(
        case_system: str, case_id: str, principal_type: PrincipalType, principal: str
    ) -> tuple[str, str, PrincipalType, str]:
        system, key = case_system.strip(), case_id.strip()
        if not system or not key:
            raise ValueError("case_system and case_id cannot be empty")
        return system, key, principal_type, normalize_principal(principal_type, principal)

    def add_case_principal(
        self, case_system: str, case_id: str, principal_type: PrincipalType, principal: str
    ) -> CasePrincipal:
        """Giv principalen adgang til sagen. Findes rækken, returneres den uændret."""
        key = self._principal_key(case_system, case_id, principal_type, principal)
        row = self.db.get(CasePrincipal, key)
        if row:
            return row
        row = CasePrincipal(
            case_system=key[0], case_id=key[1], principal_type=key[2], principal=key[3]
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def remove_case_principal(
        self, case_system: str, case_id: str, principal_type: PrincipalType, principal: str
    ) -> None:
        """Fjern principalens adgang til sagen."""
        key = self._principal_key(case_system, case_id, principal_type, principal)
        row = self.db.get(CasePrincipal, key)
        if not row:
            raise ResourceNotFoundError("Case principal", "/".join(str(k) for k in key))
        self.db.delete(row)
        self.db.commit()
