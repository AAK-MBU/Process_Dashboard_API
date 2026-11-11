"""Seed demo-data til /api/v2, der genskaber adgangsscenariet med skoler og AF-grupper.

Scenariet:

- To AF-grupper: AF-gruppe 1 med Skole A og B, AF-gruppe 2 med Skole C og D.
- Hver skole har tre kørsler af processen "Godkendelsesflow (demo)", hver knyttet til
  sin egen SBSYS-sag. Skole D har desuden en kørsel, der endnu ikke har en sag.
- Skoleleder A–D har SBSYS-adgang til sagerne på egen skole.
- AF-medarbejder 1 og 2 har SBSYS-adgang til alle sager i egen AF-gruppe.
- PUF 1 og PUF 2 har ingen SBSYS-adgang, men er deltagere på kørsler i begge
  AF-grupper. PUF 1 er også deltager på kørslen uden sag.

Alle az-idents er opdigtede. Kør fra repoets rod mod databasen i ``.env``/``DATABASE_URL``:

    uv run python scripts/seed_v2_demo.py

Scriptet afbryder uden ændringer, hvis demo-processen allerede findes.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlmodel import Session, select  # noqa: E402

from app.db.database import create_db_and_tables, engine  # noqa: E402
from app.models import (  # noqa: E402
    ParticipantAccess,
    ParticipantCreate,
    Process,
    ProcessRunCreate,
    ProcessStep,
)
from app.models.events import register_events  # noqa: E402
from app.services.access_service import RunAccessService  # noqa: E402
from app.services.run_service import ProcessRunService  # noqa: E402

PROCESS_NAME = "Godkendelsesflow (demo)"
STEPS = ["Anmodning oprettet", "Godkendt af skoleleder", "Afgørelse sendt", "Journaliseret"]

AF_GROUPS = {"AF-gruppe 1": ["Skole A", "Skole B"], "AF-gruppe 2": ["Skole C", "Skole D"]}

PERSONAS = {
    "Skoleleder A": "AZ90001",
    "Skoleleder B": "AZ90002",
    "Skoleleder C": "AZ90003",
    "Skoleleder D": "AZ90004",
    "AF-medarbejder 1": "AZ90011",
    "AF-medarbejder 2": "AZ90012",
    "PUF 1": "AZ90021",
    "PUF 2": "AZ90022",
}


def seed(db: Session) -> None:
    if db.exec(select(Process).where(Process.name == PROCESS_NAME)).first():
        print(f"'{PROCESS_NAME}' findes allerede. Intet ændret.")
        return

    process = Process(name=PROCESS_NAME, meta={"demo": "v2-adgang"})
    db.add(process)
    db.commit()
    db.refresh(process)
    steps = [ProcessStep(index=i, name=name, process_id=process.id) for i, name in enumerate(STEPS)]
    db.add_all(steps)
    db.commit()
    for step in steps:
        db.refresh(step)

    runs = ProcessRunService(db)
    access = RunAccessService(db)
    runs_by_school: dict[str, list[int]] = {}

    for group, schools in AF_GROUPS.items():
        group_no = group[-1]
        for school in schools:
            letter = school[-1]
            runs_by_school[school] = []
            for n in range(1, 4):
                case_id = f"SBSYS-26-{letter}{n:02d}"
                run = runs.create_run_with_steps(
                    ProcessRunCreate(
                        entity_id=f"elev-{letter}{n}",
                        entity_name=f"Elev {letter}{n}",
                        process_id=process.id,
                        meta={"skole": school, "af_gruppe": group},
                    )
                )
                access.set_case(run.id, case_id)
                runs_by_school[school].append(run.id)
                access.add_mock_access(PERSONAS[f"Skoleleder {letter}"], case_id)
                access.add_mock_access(PERSONAS[f"AF-medarbejder {group_no}"], case_id)

    without_case = runs.create_run_with_steps(
        ProcessRunCreate(
            entity_id="elev-D9",
            entity_name="Elev D9 (endnu ingen sag)",
            process_id=process.id,
            meta={"skole": "Skole D", "af_gruppe": "AF-gruppe 2"},
        )
    )

    approve, journalize = steps[1].id, steps[3].id
    assignments = [
        ("PUF 1", runs_by_school["Skole B"][0], approve, ParticipantAccess.ACT),
        ("PUF 1", runs_by_school["Skole C"][0], None, ParticipantAccess.VIEW),
        ("PUF 1", without_case.id, approve, ParticipantAccess.ACT),
        ("PUF 2", runs_by_school["Skole B"][1], journalize, ParticipantAccess.ACT),
        ("PUF 2", runs_by_school["Skole C"][1], approve, ParticipantAccess.ACT),
    ]
    for persona, run_id, step_id, level in assignments:
        access.add_participant(
            run_id,
            ParticipantCreate(
                az_ident=PERSONAS[persona], step_id=step_id, access=level, created_by="seed"
            ),
        )

    print(f"Oprettet '{PROCESS_NAME}' (process_id={process.id}) med 13 kørsler.\n")
    print(f"{'Persona':<18} {'X-AZ-Ident':<10} Synlige kørsler")
    for persona, az in PERSONAS.items():
        print(f"{persona:<18} {az:<10} {access.summary(az).accessible_run_count}")


def main() -> None:
    create_db_and_tables()
    register_events()
    with Session(engine) as db:
        seed(db)


if __name__ == "__main__":
    main()
