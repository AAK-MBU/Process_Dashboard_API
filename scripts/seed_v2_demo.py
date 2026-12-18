"""Seed demo-data til /api/v2: sager, adgang, workflowtyper og kørsler.

Scenariet følger adgangsmodellen:

- Enheder: Skole A–D og Dagtilbud Øst. AF-gruppe 1 har Skole A og B, AF-gruppe 2 har
  Skole C, Skole D og Dagtilbud Øst.
- Processerne "Godkendelsesflow" og "Sprog-plus". Steps, der udføres af en person, har
  ``meta.spiff_task_spec`` (BPMN-id'et i Spiff) og et ikon. De to workflowtyper
  ``godkendelsesflow`` og ``sprog-plus`` kan startes på SBSYS-sager.
- Hver skole har tre kørsler af hver proces, Dagtilbud Øst to Sprog-plus-kørsler. Hver
  kørsel har sin egen SBSYS-sag (sagsnummer fx ``SBSYS-26-A101``), og enheden står i
  ``meta.enhed``.
- Sagsadgang (``case_principal``): skolelederen står som person på sager i egen enhed
  (sagsbehandler), og AF-gruppens sikkerhedsgruppe (``sg-af-1``/``sg-af-2``) står på alle
  sager i gruppens enheder. AF-medarbejderen ser sagerne som medlem af gruppen
  (``mock_security_group_member``). PUF-medarbejdere har ingen sagsadgang og ser kun
  kørsler, de er deltagere på.
- Sagssystemets testdata (``mock_case_system_case``) har alle sager plus én sag pr. enhed,
  som API'et endnu ikke kender (``SBSYS-26-A901`` …), og én kendt sag uden kørsler
  (``SBSYS-26-B801``).
- En API-nøgle med rollen ``bff`` oprettes og udskrives én gang, eller skrives til
  filen i ``--bff-key-out`` (mode 600).

Alle navne, CPR-numre, sagsnumre og az-idents er opdigtede. Kør fra repoets rod mod
databasen i ``.env``/``DATABASE_URL``:

    uv run python scripts/seed_v2_demo.py                    # opret demo-data
    uv run python scripts/seed_v2_demo.py --reset            # slet og opret igen
    uv run python scripts/seed_v2_demo.py --spiff-url http://pov2-mock-spiff:8080

Med ``--spiff-url`` (kun mock-Spiff) får kørsler med et ventende step en Spiff-instans,
der er spolet frem til netop det step, så "Åbn opgave" virker på demo-data.
"""

import argparse
import importlib.util
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlmodel import Session, col, delete, select  # noqa: E402

from app.db.database import create_db_and_tables, engine  # noqa: E402
from app.models import (  # noqa: E402
    ApiKey,
    ApiKeyCreate,
    Case,
    CasePrincipal,
    MockCaseSystemCase,
    MockSecurityGroupMember,
    ParticipantAccess,
    ParticipantCreate,
    PrincipalType,
    Process,
    ProcessRun,
    ProcessRunCreate,
    ProcessRunParticipant,
    ProcessStep,
    ProcessStepRun,
    StepRunStatus,
    UserGroupCache,
    WorkflowType,
)
from app.models.events import register_events  # noqa: E402
from app.services.access_service import RunAccessService  # noqa: E402
from app.services.auth_service import AuthService  # noqa: E402
from app.services.run_service import ProcessRunService  # noqa: E402

DEMO_MARKER = "v2-demo"
CASE_SYSTEM = "sbsys"
BFF_KEY_NAME = "pov2-bff (demo)"

GODKENDELSE = "Godkendelsesflow"
SPROG = "Sprog-plus"


def _load_forms():
    """Mock-Spiffs modeller og svar (``scripts/mock_spiff/forms.py``)."""
    spec = importlib.util.spec_from_file_location(
        "mock_spiff_forms", ROOT / "scripts" / "mock_spiff" / "forms.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FORMS = _load_forms()


def _icon(path: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round"><path d="{path}"/></svg>'
    )


ICON_FORM = _icon(
    "M9 11h6M9 15h6M7 3h10a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"
)
ICON_CHECK = _icon("M20 6 9 17l-5-5")
ICON_SEND = _icon("M22 2 11 13M22 2l-7 20-4-9-9-4 20-7z")
ICON_ARCHIVE = _icon("M21 8v13H3V8M1 3h22v5H1zM10 12h4")


@dataclass(frozen=True)
class StepDef:
    name: str
    spiff_task_spec: str | None
    icon: str
    rerunnable: bool = False


PROCESSES: dict[str, list[StepDef]] = {
    GODKENDELSE: [
        StepDef("Anmodning oprettet", "task_anmodning", ICON_FORM),
        StepDef("Godkendt af skoleleder", "task_skoleleder", ICON_CHECK),
        StepDef("Godkendt af forvaltningen", "task_forvaltning", ICON_CHECK),
        StepDef("Afgørelse sendt", None, ICON_SEND, rerunnable=True),
        StepDef("Journaliseret", None, ICON_ARCHIVE),
    ],
    SPROG: [
        StepDef("Henvisning modtaget", "task_henvisning", ICON_FORM),
        StepDef("Sprogvurdering", "task_sprogvurdering", ICON_CHECK),
        StepDef("Tilbud oprettet", "task_tilbud", ICON_CHECK),
        StepDef("Forældre informeret", None, ICON_SEND, rerunnable=True),
    ],
}

WORKFLOW_TYPES = {
    GODKENDELSE: ("godkendelsesflow", "Godkendelsesflow", FORMS.GODKENDELSESFLOW),
    SPROG: ("sprog-plus", "Sprog-plus", FORMS.SPROG_PLUS),
}
# Beskeden, der starter Spiff-modellen med sagsdata (message start event).
START_MESSAGES = {
    GODKENDELSE: FORMS.START_GODKENDELSESFLOW,
    SPROG: FORMS.START_SPROG_PLUS,
}

AF_GROUPS = {
    "AF-gruppe 1": ["Skole A", "Skole B"],
    "AF-gruppe 2": ["Skole C", "Skole D", "Dagtilbud Øst"],
}
# Bogstav i sagsnummeret og ciffer i sags-id'et pr. enhed.
UNIT_CODES = {
    "Skole A": ("A", 1),
    "Skole B": ("B", 2),
    "Skole C": ("C", 3),
    "Skole D": ("D", 4),
    "Dagtilbud Øst": ("E", 5),
}
# Kørsler pr. enhed og proces.
RUNS_PER_UNIT: dict[str, dict[str, int]] = {
    unit: {GODKENDELSE: 3, SPROG: 3} for unit in ("Skole A", "Skole B", "Skole C", "Skole D")
}
RUNS_PER_UNIT["Dagtilbud Øst"] = {SPROG: 2}

PERSONAS = {
    "Skoleleder 1": "az90001",
    "Skoleleder 2": "az90002",
    "Skoleleder 3": "az90003",
    "Skoleleder 4": "az90004",
    "AF-medarbejder 1": "az90011",
    "AF-medarbejder 2": "az90012",
    "PUF-medarbejder 1": "az90021",
    "PUF-medarbejder 2": "az90022",
}

UNIT_LEADER = {
    "Skole A": "Skoleleder 1",
    "Skole B": "Skoleleder 2",
    "Skole C": "Skoleleder 3",
    "Skole D": "Skoleleder 4",
}
AF_STAFF = {"AF-gruppe 1": "AF-medarbejder 1", "AF-gruppe 2": "AF-medarbejder 2"}
# Sikkerhedsgruppen for hver AF-gruppe. AF-medarbejderen er medlem af sin gruppe.
AF_SECURITY_GROUP = {"AF-gruppe 1": "sg-af-1", "AF-gruppe 2": "sg-af-2"}

# Hvem udfører hvilket step. "leder" og "af" slås op ud fra kørslens enhed.
EXECUTORS: dict[str, dict[str, str]] = {
    GODKENDELSE: {"Godkendt af skoleleder": "leder", "Godkendt af forvaltningen": "af"},
    SPROG: {"Sprogvurdering": "af", "Tilbud oprettet": "leder"},
}

# PUF-tildelinger: (enhed, proces, nr.) → [(PUF, step)]. En PUF, der tildeles et step,
# AF-medarbejderen ellers udfører, overtager det.
PUF_ASSIGNMENTS: dict[tuple[str, str, int], list[tuple[str, str]]] = {
    ("Skole B", GODKENDELSE, 3): [("PUF-medarbejder 1", "Godkendt af forvaltningen")],
    ("Skole C", GODKENDELSE, 1): [("PUF-medarbejder 1", "Godkendt af forvaltningen")],
    ("Skole A", SPROG, 3): [("PUF-medarbejder 2", "Sprogvurdering")],
    ("Skole B", SPROG, 3): [("PUF-medarbejder 2", "Sprogvurdering")],
    ("Skole C", SPROG, 1): [("PUF-medarbejder 2", "Sprogvurdering")],
    ("Skole D", SPROG, 1): [
        ("PUF-medarbejder 1", "Sprogvurdering"),
        ("PUF-medarbejder 2", "Forældre informeret"),
    ],
    ("Dagtilbud Øst", SPROG, 1): [("PUF-medarbejder 2", "Sprogvurdering")],
}

S, AR, F, P = (
    StepRunStatus.SUCCESS,
    StepRunStatus.ACTION_REQUIRED,
    StepRunStatus.FAILED,
    StepRunStatus.PENDING,
)
PROGRESS: dict[str, list[list[StepRunStatus]]] = {
    GODKENDELSE: [[S, AR, P, P, P], [S, S, S, F, P], [S, S, S, S, S]],
    SPROG: [[S, AR, P, P], [S, S, S, S], [S, S, S, F]],
}

# Opdigtede børn: (navn, fødselsdato DDMMÅÅ). Løbenummeret 0000 er ikke et gyldigt CPR.
PUPILS = [
    ("Emma Lund", "120315"), ("Oliver Bak", "030714"), ("Freja Holt", "220917"),
    ("William Kjær", "081114"), ("Ida Vinther", "150218"), ("Noah Bøgh", "270515"),
    ("Alma Krog", "010616"), ("Lucas Dam", "190714"), ("Clara Brink", "051115"),
    ("Oscar Lind", "110319"), ("Karla Friis", "240613"), ("Malthe Skov", "090816"),
    ("Ella Bach", "170412"), ("Victor Ravn", "300118"), ("Agnes Juhl", "061014"),
    ("Elias Vang", "211213"), ("Asta Hede", "140516"), ("Carl Mose", "020917"),
    ("Luna Thy", "250315"), ("Arthur Sand", "180614"), ("Olivia Kirk", "071016"),
    ("Valdemar Ry", "291115"), ("Ellen Kold", "130217"), ("August Ege", "040814"),
    ("Sofie Lyng", "160320"), ("Johan Mark", "280221"),
]  # fmt: skip


def unit_group(unit: str) -> str:
    return next(group for group, units in AF_GROUPS.items() if unit in units)


def case_users_for_unit(unit: str) -> list[str]:
    """az-idents, der står som person på sager i enheden: lederen (sagsbehandler)."""
    return [PERSONAS[UNIT_LEADER[unit]]] if unit in UNIT_LEADER else []


def case_groups_for_unit(unit: str) -> list[str]:
    """Sikkerhedsgrupper på sager i enheden: AF-gruppens sikkerhedsgruppe."""
    return [AF_SECURITY_GROUP[unit_group(unit)]]


def group_members() -> dict[str, list[str]]:
    """Medlemmer af demo-sikkerhedsgrupperne i gruppeopslagets testdata."""
    return {key: [PERSONAS[AF_STAFF[group]]] for group, key in AF_SECURITY_GROUP.items()}


@dataclass
class PlannedRun:
    """En kørsel i scenariet, før den oprettes."""

    case_id: str
    case_number: str
    unit: str
    af_group: str
    process: str
    number: int
    pupil: str
    birth: str
    progress: list[StepRunStatus]
    assignments: list[tuple[str, str]]  # (step, persona), der udfører steppet


@dataclass(frozen=True)
class PlannedCase:
    case_id: str
    case_number: str
    unit: str
    known: bool  # findes i ``case`` efter seedet


def _step_assignments(
    process_name: str, people: dict[str, str | None], pufs: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    executors = {
        step: people[role]
        for step, role in EXECUTORS[process_name].items()
        if people.get(role) is not None
    }
    for _, step in pufs:
        if executors.get(step) == people["af"]:
            del executors[step]
    return list(executors.items()) + [(step, puf) for puf, step in pufs]


def plan() -> list[PlannedRun]:
    """Scenariets kørsler med sag, barn, stepstatus og hvem der udfører hvilke steps."""
    planned = []
    pupils = iter(PUPILS)
    for unit, per_process in RUNS_PER_UNIT.items():
        group = unit_group(unit)
        letter, digit = UNIT_CODES[unit]
        people = {"leder": UNIT_LEADER.get(unit), "af": AF_STAFF[group]}
        for process_no, process_name in enumerate(PROCESSES, 1):
            for n in range(1, per_process.get(process_name, 0) + 1):
                name, birth = next(pupils)
                pufs = PUF_ASSIGNMENTS.get((unit, process_name, n), [])
                planned.append(
                    PlannedRun(
                        case_id=f"26{digit}{process_no}{n:02d}",
                        case_number=f"SBSYS-26-{letter}{process_no}{n:02d}",
                        unit=unit,
                        af_group=group,
                        process=process_name,
                        number=n,
                        pupil=name,
                        birth=birth,
                        progress=PROGRESS[process_name][n - 1],
                        assignments=_step_assignments(process_name, people, pufs),
                    )
                )
    return planned


def extra_cases() -> list[PlannedCase]:
    """Sager uden kørsler: én kendt (B801) og én ukendt pr. enhed (x901)."""
    cases = [PlannedCase("262801", "SBSYS-26-B801", "Skole B", known=True)]
    for unit, (letter, digit) in UNIT_CODES.items():
        cases.append(PlannedCase(f"26{digit}901", f"SBSYS-26-{letter}901", unit, known=False))
    return cases


def expected_visibility() -> dict[str, list[str]]:
    """Facit: sagsnumrene på de kørsler, hver testbruger skal kunne se.

    Udledt af rollerne (leder: egen enhed, AF: egen gruppe, alle: tildelte steps) uden
    API'ets adgangstjek.
    """
    result: dict[str, list[str]] = {persona: [] for persona in PERSONAS}
    for run in plan():
        seen = {AF_STAFF[run.af_group]}
        if run.unit in UNIT_LEADER:
            seen.add(UNIT_LEADER[run.unit])
        seen |= {persona for _, persona in run.assignments}
        for persona in seen:
            result[persona].append(run.case_number)
    return {persona: sorted(cases) for persona, cases in result.items()}


def find_demo_processes(db: Session) -> list[Process]:
    """Demo-processerne, genkendt på navn og ``meta.demo``."""
    rows = db.exec(select(Process).where(col(Process.name).in_(list(PROCESSES)))).all()
    return [p for p in rows if (p.meta or {}).get("demo") == DEMO_MARKER]


def _demo_case_ids() -> list[str]:
    return [r.case_id for r in plan()] + [c.case_id for c in extra_cases()]


def reset(db: Session) -> None:
    """Slet demo-processerne med alt, der hænger på dem, og demo-sagerne."""
    process_ids = [p.id for p in find_demo_processes(db)]
    if process_ids:
        run_ids = list(
            db.exec(select(ProcessRun.id).where(col(ProcessRun.process_id).in_(process_ids))).all()
        )
        if run_ids:
            db.exec(
                delete(ProcessRunParticipant).where(col(ProcessRunParticipant.run_id).in_(run_ids))
            )
            db.exec(delete(ProcessStepRun).where(col(ProcessStepRun.run_id).in_(run_ids)))
            db.exec(delete(ProcessRun).where(col(ProcessRun.id).in_(run_ids)))
        db.exec(delete(WorkflowType).where(col(WorkflowType.process_id).in_(process_ids)))
        db.exec(delete(ProcessStep).where(col(ProcessStep.process_id).in_(process_ids)))
        db.exec(delete(Process).where(col(Process.id).in_(process_ids)))
    case_ids = _demo_case_ids()
    db.exec(
        delete(MockSecurityGroupMember).where(
            col(MockSecurityGroupMember.group_key).in_(list(AF_SECURITY_GROUP.values()))
        )
    )
    db.exec(delete(UserGroupCache).where(col(UserGroupCache.az_ident).in_(list(PERSONAS.values()))))
    for model in (CasePrincipal, Case, MockCaseSystemCase):
        db.exec(
            delete(model).where(model.case_system == CASE_SYSTEM, col(model.case_id).in_(case_ids))
        )
    db.commit()
    print(f"Slettet {len(process_ids)} demo-processer og demo-sagerne.")


def _create_process(db: Session, name: str) -> dict[str, ProcessStep]:
    process = Process(name=name, meta={"demo": DEMO_MARKER}, retention_months=60)
    db.add(process)
    db.commit()
    db.refresh(process)
    steps = []
    for i, definition in enumerate(PROCESSES[name]):
        meta = {"icon": definition.icon}
        if definition.spiff_task_spec:
            meta["spiff_task_spec"] = definition.spiff_task_spec
        steps.append(
            ProcessStep(
                index=i,
                name=definition.name,
                process_id=process.id,
                is_rerunnable=definition.rerunnable,
                rerun_config={"max_retries": 3} if definition.rerunnable else {},
                meta=meta,
            )
        )
    db.add_all(steps)
    key, label, model = WORKFLOW_TYPES[name]
    db.add(
        WorkflowType(
            key=key,
            label=label,
            case_system=CASE_SYSTEM,
            process_id=process.id,
            spiff_model=model,
            spiff_message_name=START_MESSAGES[name],
        )
    )
    db.commit()
    for step in steps:
        db.refresh(step)
    return {step.name: step for step in steps}


def _set_progress(db: Session, run: ProcessRun, statuses: list[StepRunStatus]) -> None:
    """Sæt stepstatus i stepenes rækkefølge. Kørslens status følger via events."""
    for step_run, status in zip(
        sorted(run.steps, key=lambda s: s.step_index or 0), statuses, strict=True
    ):
        step_run.status = status
        if status == StepRunStatus.FAILED:
            step_run.failure = {"message": "Demo: SBSYS svarede ikke"}
            step_run.rerun_config = {**(step_run.rerun_config or {}), "workitem_id": 9000 + run.id}
        db.add(step_run)
    db.commit()


def _link_waiting_task(db: Session, spiff, run: ProcessRun, item: PlannedRun) -> None:
    """Kobl det ventende step-run til instansens klare task (``spiff_task_guid``), som
    lytteren/afstemningen ville have gjort."""
    _, _, model = WORKFLOW_TYPES[item.process]
    ready = spiff.list_ready_tasks(model, run.spiff_instance_id)
    db.refresh(run)
    for step_run in run.steps:
        if step_run.status != StepRunStatus.ACTION_REQUIRED:
            continue
        spec = (step_run.step.meta or {}).get("spiff_task_spec") if step_run.step else None
        task = next((t for t in ready if t.task_spec == spec), None)
        if task is not None:
            step_run.spiff_task_guid = task.guid
            db.add(step_run)
    db.commit()


def _spiff_instance(spiff, item: PlannedRun) -> str | None:
    """Start en mock-Spiff-instans og spol den frem til kørslens ventende step."""
    if spiff is None or StepRunStatus.ACTION_REQUIRED not in item.progress:
        return None
    _, _, model = WORKFLOW_TYPES[item.process]
    waiting = PROCESSES[item.process][item.progress.index(StepRunStatus.ACTION_REQUIRED)]
    instance_id = spiff.start_instance(
        model,
        {
            "case_system": CASE_SYSTEM,
            "case_id": item.case_id,
            "case_number": item.case_number,
            "enhed": item.unit,
        },
        message_name=START_MESSAGES[item.process],
    )
    for _ in range(len(PROCESSES[item.process])):
        ready = spiff.list_ready_tasks(model, instance_id)
        if not ready or ready[0].task_spec == waiting.spiff_task_spec:
            break
        spiff.put_task(instance_id, ready[0].guid, FORMS.SAMPLE_ANSWERS[ready[0].task_spec])
    return instance_id


def backfill_start_messages(db: Session) -> None:
    """Sæt startbeskeden på demo-workflowtyper fra før feltet fandtes."""
    keys = {key: START_MESSAGES[name] for name, (key, _, _) in WORKFLOW_TYPES.items()}
    changed = False
    for workflow in db.exec(
        select(WorkflowType).where(col(WorkflowType.key).in_(list(keys)))
    ).all():
        if not workflow.spiff_message_name:
            workflow.spiff_message_name = keys[workflow.key]
            db.add(workflow)
            changed = True
    if changed:
        db.commit()
        print("Startbeskeder sat på demo-workflowtyperne.")


def seed(db: Session, spiff=None) -> list[PlannedRun]:
    """Opret processer, workflowtyper, sager, adgang, kørsler og deltagere.

    Returns:
        De planlagte kørsler, eller en tom liste, hvis demo-processerne findes i forvejen
    """
    if find_demo_processes(db):
        backfill_start_messages(db)
        print("Demo-processerne findes allerede. Intet ændret (brug --reset for at genskabe).")
        return []

    steps_by_process = {name: _create_process(db, name) for name in PROCESSES}
    runs = ProcessRunService(db)
    access = RunAccessService(db)
    planned = plan()

    # Gruppeopslagets testdata: AF-medarbejderne er medlem af deres sikkerhedsgruppe.
    for key, members in group_members().items():
        for az in members:
            db.add(MockSecurityGroupMember(group_key=key, az_ident=az))

    # Sagssystemets testdata: alle sager med adgang efter enhed.
    all_cases = [PlannedCase(r.case_id, r.case_number, r.unit, True) for r in planned]
    all_cases += extra_cases()
    for item in all_cases:
        db.add(
            MockCaseSystemCase(
                case_system=CASE_SYSTEM,
                case_id=item.case_id,
                case_number=item.case_number,
                enhed=item.unit,
                title=f"Sag i {item.unit}",
                access=case_users_for_unit(item.unit),
                groups=case_groups_for_unit(item.unit),
            )
        )
        if item.known:
            db.add(
                Case(
                    case_system=CASE_SYSTEM,
                    case_id=item.case_id,
                    case_number=item.case_number,
                    enhed=item.unit,
                    created_by="seed_v2_demo",
                    principals_synced_at=datetime.now(UTC).replace(tzinfo=None),
                )
            )
            principals = [(PrincipalType.USER, az) for az in case_users_for_unit(item.unit)]
            principals += [(PrincipalType.GROUP, g) for g in case_groups_for_unit(item.unit)]
            for principal_type, principal in principals:
                db.add(
                    CasePrincipal(
                        case_system=CASE_SYSTEM,
                        case_id=item.case_id,
                        principal_type=principal_type,
                        principal=principal,
                    )
                )
    db.commit()

    for item in planned:
        steps = steps_by_process[item.process]
        run = runs.create_run_with_steps(
            ProcessRunCreate(
                entity_id=f"{item.birth}-0000",
                entity_name=item.pupil,
                process_id=next(iter(steps.values())).process_id,
                meta={
                    "cpr": f"{item.birth}-0000",
                    "name": item.pupil,
                    "enhed": item.unit,
                    "af_gruppe": item.af_group,
                    "case_number": item.case_number,
                    "workflow": WORKFLOW_TYPES[item.process][0],
                },
            )
        )
        run.case_system = CASE_SYSTEM
        run.case_id = item.case_id
        run.spiff_instance_id = _spiff_instance(spiff, item)
        db.add(run)
        db.commit()
        _set_progress(db, run, item.progress)
        if run.spiff_instance_id:
            _link_waiting_task(db, spiff, run, item)
        for step, persona in item.assignments:
            access.add_participant(
                run.id,
                ParticipantCreate(
                    principal=PERSONAS[persona],
                    step_id=steps[step].id,
                    access=ParticipantAccess.ACT,
                    created_by="seed_v2_demo",
                ),
            )
    return planned


def visible_cases(db: Session) -> dict[str, list[str]]:
    """Sagsnumrene på de kørsler, hver testbruger kan se ifølge API'ets adgangstjek."""
    access = RunAccessService(db)
    process_ids = [p.id for p in find_demo_processes(db)]
    result = {}
    for persona, az in PERSONAS.items():
        rows = db.exec(
            select(ProcessRun)
            .where(col(ProcessRun.process_id).in_(process_ids), access.accessible_clause(az))
            .order_by(ProcessRun.id)
        ).all()
        result[persona] = sorted((run.meta or {}).get("case_number") for run in rows)
    return result


def ensure_bff_key(db: Session, key_out: str | None, force: bool) -> str | None:
    """Opret en nøgle med rollen ``bff``, når seedet oprettede data, eller filen mangler/er tom.

    Returns:
        Den nye nøgle, eller None hvis ingen blev oprettet
    """
    has_key = bool(key_out) and os.path.exists(key_out) and os.path.getsize(key_out) > 0
    if not force and (not key_out or has_key):
        return None
    created = AuthService(db).create_api_key(
        ApiKeyCreate(name=BFF_KEY_NAME, role="bff", description="Demo-nøgle til BFF'en")
    )
    if key_out:
        fd = os.open(key_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(created.key + "\n")
        os.chmod(key_out, 0o600)
        print(f"BFF-nøgle (rolle bff) skrevet til {key_out}")
    else:
        print(f"BFF-nøgle (rolle bff), vises kun nu: {created.key}")
    # Deaktivér ældre demo-nøgler, så kun den nye virker.
    for old in db.exec(select(ApiKey).where(ApiKey.name == BFF_KEY_NAME)).all():
        if old.id != created.id and old.is_active:
            old.is_active = False
            db.add(old)
    db.commit()
    return created.key


def _spiff_client(url: str | None):
    if not url:
        return None
    from app.integrations.spiff import SpiffClient, SpiffError

    client = SpiffClient(url)
    for _ in range(30):
        try:
            client._json(client._request("GET", "/health"))
            return client
        except SpiffError:
            time.sleep(1)
    print(f"Mock-Spiff svarer ikke på {url}; kørslerne får ingen Spiff-instans.")
    return None


def report(db: Session, planned: list[PlannedRun]) -> None:
    print(f"Oprettet {len(planned)} kørsler i {' og '.join(PROCESSES)}.\n")
    print(f"{'Testbruger':<18} {'az-ident':<9} {'Antal':>5}  Synlige sager")
    for persona, cases in visible_cases(db).items():
        shown = ", ".join(cases) if len(cases) <= 5 else f"{cases[0]} … {cases[-1]}"
        print(f"{persona:<18} {PERSONAS[persona]:<9} {len(cases):>5}  {shown}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed demo-data til /api/v2.")
    parser.add_argument("--reset", action="store_true", help="slet demo-data og opret igen")
    parser.add_argument("--bff-key-out", help="skriv den nye bff-nøgle til denne fil (mode 600)")
    parser.add_argument("--spiff-url", help="mock-Spiff, som demo-kørslerne får instanser i")
    args = parser.parse_args()
    create_db_and_tables()
    register_events()
    with Session(engine) as db:
        if args.reset:
            reset(db)
        planned = seed(db, _spiff_client(args.spiff_url))
        if planned:
            report(db, planned)
        ensure_bff_key(db, args.bff_key_out, force=bool(planned))


if __name__ == "__main__":
    main()
