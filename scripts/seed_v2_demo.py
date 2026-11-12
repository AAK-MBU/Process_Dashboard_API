"""Seed demo-data til /api/v2, der viser datastyringen på X-AZ-Ident.

Scenariet følger tegningen "Adgangsmodel":

- To AF-grupper: AF-gruppe 1 med Skole A og B, AF-gruppe 2 med Skole C og D.
- To processer, "Godkendelsesflow" og "Sprog-plus". Hver skole har tre kørsler af
  hver, i alt 24 kørsler. Alle kørsler er knyttet til deres egen SBSYS-sag.
- Skoleleder 1–4 har SBSYS-adgang til sagerne på egen skole (Skole A–D).
- AF-medarbejder 1 og 2 har SBSYS-adgang til alle sager i egen AF-gruppe.
- PUF-medarbejder 1 og 2 har ingen SBSYS-adgang. De ser kun de kørsler, de er tildelt som
  deltagere, på tværs af AF-grupperne. Én Sprog-plus-kørsel på Skole D har begge PUF-medarbejdere.
- Hver kørsel har medarbejdere tildelt de steps, de skal udføre (deltagere med
  ``access=act``): skolelederen og AF-medarbejderen på godkendelses- og tilbudssteps,
  PUF-medarbejderne på deres tildelte steps.

Alle navne, CPR-numre, sagsnumre og az-idents er opdigtede. Kør fra repoets rod mod
databasen i ``.env``/``DATABASE_URL``:

    uv run python scripts/seed_v2_demo.py           # opret demo-data
    uv run python scripts/seed_v2_demo.py --reset   # slet demo-data og opret det igen

Uden ``--reset`` afbryder scriptet uden ændringer, hvis demo-processerne findes.
``--reset`` sletter kun processer, der er markeret med ``meta.demo = "v2-adgang"``,
samt deres steps, kørsler og deltagere og demo-personernes rækker i mock-tabellen.
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlmodel import Session, col, delete, select  # noqa: E402

from app.db.database import create_db_and_tables, engine  # noqa: E402
from app.models import (  # noqa: E402
    ParticipantAccess,
    ParticipantCreate,
    Process,
    ProcessRun,
    ProcessRunCreate,
    ProcessRunParticipant,
    ProcessStep,
    ProcessStepRun,
    SbsysCaseAccessMock,
    StepRunStatus,
)
from app.models.events import register_events  # noqa: E402
from app.services.access_service import RunAccessService  # noqa: E402
from app.services.run_service import ProcessRunService  # noqa: E402

DEMO_MARKER = "v2-adgang"

GODKENDELSE = "Godkendelsesflow"
SPROG = "Sprog-plus"

PROCESSES: dict[str, list[str]] = {
    GODKENDELSE: [
        "Anmodning oprettet",
        "Godkendt af skoleleder",
        "Godkendt af forvaltningen",
        "Afgørelse sendt",
        "Journaliseret",
    ],
    SPROG: [
        "Henvisning modtaget",
        "Sprogvurdering",
        "Tilbud oprettet",
        "Forældre informeret",
    ],
}

AF_GROUPS = {"AF-gruppe 1": ["Skole A", "Skole B"], "AF-gruppe 2": ["Skole C", "Skole D"]}

PERSONAS = {
    "Skoleleder 1": "AZ90001",
    "Skoleleder 2": "AZ90002",
    "Skoleleder 3": "AZ90003",
    "Skoleleder 4": "AZ90004",
    "AF-medarbejder 1": "AZ90011",
    "AF-medarbejder 2": "AZ90012",
    "PUF-medarbejder 1": "AZ90021",
    "PUF-medarbejder 2": "AZ90022",
}

SCHOOL_LEADER = {
    "Skole A": "Skoleleder 1",
    "Skole B": "Skoleleder 2",
    "Skole C": "Skoleleder 3",
    "Skole D": "Skoleleder 4",
}
AF_STAFF = {"AF-gruppe 1": "AF-medarbejder 1", "AF-gruppe 2": "AF-medarbejder 2"}

# Hvem udfører hvilket step. "skoleleder" og "af" slås op ud fra kørslens skole.
EXECUTORS: dict[str, dict[str, str]] = {
    GODKENDELSE: {"Godkendt af skoleleder": "skoleleder", "Godkendt af forvaltningen": "af"},
    SPROG: {"Sprogvurdering": "af", "Tilbud oprettet": "skoleleder"},
}

# PUF-tildelinger fra tegningen: (skole, proces, nr. 1–3) → [(PUF, step)].
# En PUF, der tildeles et step, AF-medarbejderen ellers udfører, overtager det.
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
}

# Stepstatus pr. kørsel (nr. 1–3), så overblikket viser kørsler i forskellige faser.
S, R, F, P = (
    StepRunStatus.SUCCESS,
    StepRunStatus.RUNNING,
    StepRunStatus.FAILED,
    StepRunStatus.PENDING,
)
PROGRESS: dict[str, list[list[StepRunStatus]]] = {
    GODKENDELSE: [[S, R, P, P, P], [S, S, S, F, P], [S, S, S, S, S]],
    SPROG: [[S, R, P, P], [S, S, S, S], [F, P, P, P]],
}

# Opdigtede elever: (navn, fødselsdato DDMMÅÅ). Løbenummeret 0000 er ikke et gyldigt CPR.
PUPILS = [
    ("Emma Lund", "120315"), ("Oliver Bak", "030714"), ("Freja Holt", "220917"),
    ("William Kjær", "081114"), ("Ida Vinther", "150218"), ("Noah Bøgh", "270515"),
    ("Alma Krog", "010616"), ("Lucas Dam", "190714"), ("Clara Brink", "051115"),
    ("Oscar Lind", "110319"), ("Karla Friis", "240613"), ("Malthe Skov", "090816"),
    ("Ella Bach", "170412"), ("Victor Ravn", "300118"), ("Agnes Juhl", "061014"),
    ("Elias Vang", "211213"), ("Asta Hede", "140516"), ("Carl Mose", "020917"),
    ("Luna Thy", "250315"), ("Arthur Sand", "180614"), ("Olivia Kirk", "071016"),
    ("Valdemar Ry", "291115"), ("Ellen Kold", "130217"), ("August Ege", "040814"),
]  # fmt: skip


@dataclass
class PlannedRun:
    """En kørsel i scenariet, før den oprettes."""

    case_id: str
    school: str
    af_group: str
    process: str
    pupil: str
    birth: str
    progress: list[StepRunStatus]
    assignments: list[tuple[str, str]]  # (step, testbruger), der udfører steppet


@dataclass
class DemoRun:
    """En oprettet demo-kørsel."""

    run_id: int
    case_id: str
    school: str
    process: str
    pupil: str


def plan() -> list[PlannedRun]:
    """Scenariets 24 kørsler med sag, elev, stepstatus og hvem der udfører hvilke steps."""
    planned = []
    pupils = iter(PUPILS)
    for group, schools in AF_GROUPS.items():
        for school in schools:
            people = {"skoleleder": SCHOOL_LEADER[school], "af": AF_STAFF[group]}
            for process_no, process_name in enumerate(PROCESSES, 1):
                for n in range(1, 4):
                    name, birth = next(pupils)
                    pufs = PUF_ASSIGNMENTS.get((school, process_name, n), [])
                    planned.append(
                        PlannedRun(
                            case_id=f"SBSYS-26-{school[-1]}{process_no}{n:02d}",
                            school=school,
                            af_group=group,
                            process=process_name,
                            pupil=name,
                            birth=birth,
                            progress=PROGRESS[process_name][n - 1],
                            assignments=_step_assignments(process_name, people, pufs),
                        )
                    )
    return planned


def expected_visibility() -> dict[str, list[str]]:
    """Facit: de sager, hver testbruger skal kunne se, udledt af rollerne i scenariet.

    Skoleledere ser egen skole, AF-medarbejdere egen AF-gruppe (begge via SBSYS), og
    alle ser de kørsler, hvor de er tildelt et step. Bruger ikke API'ets adgangstjek.
    """
    result: dict[str, list[str]] = {persona: [] for persona in PERSONAS}
    for run in plan():
        seen = {SCHOOL_LEADER[run.school], AF_STAFF[run.af_group]}
        seen |= {persona for _, persona in run.assignments}
        for persona in seen:
            result[persona].append(run.case_id)
    return {persona: sorted(cases) for persona, cases in result.items()}


def find_demo_processes(db: Session) -> list[Process]:
    """Demo-processerne, genkendt på navn og ``meta.demo``."""
    rows = db.exec(select(Process).where(col(Process.name).in_(list(PROCESSES)))).all()
    return [p for p in rows if (p.meta or {}).get("demo") == DEMO_MARKER]


def reset(db: Session) -> None:
    """Slet demo-processerne med alt, der hænger på dem, og demo-personernes SBSYS-adgang."""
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
        db.exec(delete(ProcessStep).where(col(ProcessStep.process_id).in_(process_ids)))
        db.exec(delete(Process).where(col(Process.id).in_(process_ids)))
    db.exec(
        delete(SbsysCaseAccessMock).where(
            col(SbsysCaseAccessMock.az_ident).in_(list(PERSONAS.values()))
        )
    )
    db.commit()
    print(f"Slettet {len(process_ids)} demo-processer og demo-personernes SBSYS-adgang.")


def _create_process(db: Session, name: str) -> dict[str, ProcessStep]:
    """Opret processen med steps og returnér steps efter navn."""
    process = Process(name=name, meta={"demo": DEMO_MARKER})
    db.add(process)
    db.commit()
    db.refresh(process)
    steps = [
        ProcessStep(index=i, name=step, process_id=process.id)
        for i, step in enumerate(PROCESSES[name])
    ]
    db.add_all(steps)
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
        db.add(step_run)
    db.commit()


def _step_assignments(
    process_name: str, people: dict[str, str], pufs: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """(step, testbruger) for de medarbejdere, der skal udføre steps på kørslen."""
    executors = {step: people[role] for step, role in EXECUTORS[process_name].items()}
    for _, step in pufs:
        if executors.get(step) == people["af"]:
            del executors[step]
    return list(executors.items()) + [(step, puf) for puf, step in pufs]


def seed(db: Session) -> list[DemoRun]:
    """Opret demo-processerne, kørslerne, SBSYS-adgangen og deltagerne.

    Returns:
        De oprettede kørsler, eller en tom liste, hvis demo-processerne findes i forvejen
    """
    if find_demo_processes(db):
        print("Demo-processerne findes allerede. Intet ændret (brug --reset for at genskabe).")
        return []

    steps_by_process = {name: _create_process(db, name) for name in PROCESSES}
    runs = ProcessRunService(db)
    access = RunAccessService(db)
    created: list[DemoRun] = []

    for item in plan():
        steps = steps_by_process[item.process]
        run = runs.create_run_with_steps(
            ProcessRunCreate(
                entity_id=f"{item.birth}-0000",
                entity_name=item.pupil,
                process_id=next(iter(steps.values())).process_id,
                meta={
                    "cpr": f"{item.birth}-0000",
                    "name": item.pupil,
                    "skole": item.school,
                    "af_gruppe": item.af_group,
                },
            )
        )
        # SBSYS-adgang: skolelederen på egen skole og AF-medarbejderen i egen AF-gruppe.
        access.set_case(run.id, item.case_id)
        access.add_mock_access(PERSONAS[SCHOOL_LEADER[item.school]], item.case_id)
        access.add_mock_access(PERSONAS[AF_STAFF[item.af_group]], item.case_id)
        _set_progress(db, run, item.progress)

        for step, persona in item.assignments:
            access.add_participant(
                run.id,
                ParticipantCreate(
                    az_ident=PERSONAS[persona],
                    step_id=steps[step].id,
                    access=ParticipantAccess.ACT,
                    created_by="seed_v2_demo",
                ),
            )
        created.append(DemoRun(run.id, item.case_id, item.school, item.process, item.pupil))
    return created


def visible_cases(db: Session, created: list[DemoRun]) -> dict[str, list[str]]:
    """Sagsnumrene på de demo-kørsler, hver testbruger kan se."""
    access = RunAccessService(db)
    by_id = {run.run_id: run for run in created}
    result = {}
    for persona, az in PERSONAS.items():
        visible = db.exec(
            select(ProcessRun.id)
            .where(col(ProcessRun.id).in_(list(by_id)), access.accessible_clause(az))
            .order_by(ProcessRun.id)
        ).all()
        result[persona] = [by_id[run_id].case_id for run_id in visible]
    return result


def report(db: Session, created: list[DemoRun]) -> None:
    """Udskriv hvem der ser hvad, og et eksempel på et kald."""
    print(f"Oprettet {len(created)} kørsler i {' og '.join(PROCESSES)}.\n")
    print(f"{'Testbruger':<18} {'X-AZ-Ident':<10} {'Antal':>5}  Synlige sager")
    for persona, cases in visible_cases(db, created).items():
        shown = ", ".join(cases) if len(cases) <= 6 else f"{cases[0]} … {cases[-1]}"
        print(f"{persona:<18} {PERSONAS[persona]:<10} {len(cases):>5}  {shown}")
    print(
        '\nPrøv fx: curl -H "X-API-Key: $KEY" -H "X-AZ-Ident: AZ90021" '
        '"http://localhost:8000/api/v2/runs/overview"'
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed demo-data til /api/v2.")
    parser.add_argument(
        "--reset", action="store_true", help="slet demo-data, før det oprettes igen"
    )
    args = parser.parse_args()
    create_db_and_tables()
    register_events()
    with Session(engine) as db:
        if args.reset:
            reset(db)
        created = seed(db)
        if created:
            report(db, created)


if __name__ == "__main__":
    main()
