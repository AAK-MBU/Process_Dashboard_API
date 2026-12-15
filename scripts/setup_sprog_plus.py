"""Opsætning af Sprog+-testflowet i API'et: processen "Sprog+" og workflowtypen ``sprog-plus``.

Modellen i Spiff er ``procesoverblik-workflow-test/sprog-plus`` fra
``procesoverblik-2.0/spiff-testflow/model-sprog-plus`` og startes med beskeden
``procesoverblik_sprog_plus_start``. Startformularen hentes fra Spiff.

Steps (``process_step.meta``):

- "Skoleleders godkendelse": ``spiff_task_spec=Task_godkend_skoleleder`` og
  ``assign_from_start_field=skoleleder``, så den skoleleder, der vælges i startformularen,
  bliver deltager på steppet, og kun vedkommende får handlingen.
- "PUF-godkendelse": ``spiff_task_spec=Task_godkend_puf``.

Scriptet er idempotent: findes processen (genkendt på navn og ``meta.setup``), opdateres
steps' meta og workflowtypen. Kør fra repoets rod mod databasen i ``.env``/``DATABASE_URL``:

    uv run python scripts/setup_sprog_plus.py
    uv run python scripts/setup_sprog_plus.py --mock-case 262901 --access az12345 --access az22222
    uv run python scripts/setup_sprog_plus.py --bff-key-out ./bff-api-key.txt

``--mock-case`` lægger en sag i sagssystemets testdata (kun til ``SBSYS_CLIENT=testdata``)
med de angivne az-idents som personer på sagen. ``--bff-key-out`` opretter en API-nøgle
med rollen ``bff`` og skriver den til filen (mode 600), hvis filen mangler eller er tom.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlmodel import Session, select  # noqa: E402

from app.db.database import create_db_and_tables, engine  # noqa: E402
from app.models import (  # noqa: E402
    MockCaseSystemCase,
    Process,
    ProcessStep,
    WorkflowType,
    normalize_az_ident,
)

PROCESS_NAME = "Sprog+"
SETUP_MARKER = "sprog_plus"
WORKFLOW_KEY = "sprog-plus"
CASE_SYSTEM = "sbsys"
SPIFF_MODEL = "procesoverblik-workflow-test/sprog-plus"
SPIFF_MESSAGE = "procesoverblik_sprog_plus_start"

STEPS = [
    (
        "Skoleleders godkendelse",
        {"spiff_task_spec": "Task_godkend_skoleleder", "assign_from_start_field": "skoleleder"},
    ),
    ("PUF-godkendelse", {"spiff_task_spec": "Task_godkend_puf"}),
]


def find_process(db: Session) -> Process | None:
    rows = db.exec(select(Process).where(Process.name == PROCESS_NAME)).all()
    return next((p for p in rows if (p.meta or {}).get("setup") == SETUP_MARKER), None)


def setup(db: Session) -> Process:
    """Opret eller opdatér processen, dens steps og workflowtypen. Returnerer processen."""
    process = find_process(db)
    if process is None:
        process = Process(name=PROCESS_NAME, meta={"setup": SETUP_MARKER}, retention_months=60)
        db.add(process)
        db.commit()
        db.refresh(process)
    existing = {
        s.index: s
        for s in db.exec(select(ProcessStep).where(ProcessStep.process_id == process.id)).all()
        if s.deleted_at is None
    }
    for index, (name, meta) in enumerate(STEPS):
        step = existing.get(index) or ProcessStep(index=index, process_id=process.id, name=name)
        step.name = name
        step.meta = {**(step.meta or {}), **meta}
        db.add(step)
    workflow = db.get(WorkflowType, WORKFLOW_KEY) or WorkflowType(
        key=WORKFLOW_KEY,
        label=PROCESS_NAME,
        case_system=CASE_SYSTEM,
        process_id=process.id,
        spiff_model=SPIFF_MODEL,
    )
    workflow.label = PROCESS_NAME
    workflow.case_system = CASE_SYSTEM
    workflow.process_id = process.id
    workflow.spiff_model = SPIFF_MODEL
    workflow.spiff_message_name = SPIFF_MESSAGE
    db.add(workflow)
    db.commit()
    db.refresh(process)
    return process


def add_mock_case(
    db: Session,
    case_id: str,
    access: list[str],
    case_number: str | None = None,
    enhed: str = "Testskolen",
) -> MockCaseSystemCase:
    """Læg sagen i sagssystemets testdata (opret eller erstat)."""
    row = db.get(MockCaseSystemCase, (CASE_SYSTEM, case_id)) or MockCaseSystemCase(
        case_system=CASE_SYSTEM, case_id=case_id, case_number=case_number or f"SPROG-{case_id}"
    )
    row.case_number = case_number or row.case_number
    row.enhed = enhed
    row.title = "Sprog+-testsag"
    row.access = sorted({normalize_az_ident(az) for az in access})
    db.add(row)
    db.commit()
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description="Opsæt Sprog+-testflowet i API'et.")
    parser.add_argument("--mock-case", help="Sags-id i sagssystemets testdata")
    parser.add_argument("--access", action="append", default=[], help="az-ident på testsagen")
    parser.add_argument("--case-number", help="Sagsnummer på testsagen")
    parser.add_argument("--enhed", default="Testskolen", help="Enhed på testsagen")
    parser.add_argument("--bff-key-out", help="Opret en bff-nøgle og skriv den hertil")
    args = parser.parse_args()

    create_db_and_tables()
    with Session(engine) as db:
        process = setup(db)
        print(f"Proces '{process.name}' (id {process.id}) og workflowtype '{WORKFLOW_KEY}' er klar")
        print(f"  Spiff-model {SPIFF_MODEL}, besked {SPIFF_MESSAGE}")
        if args.mock_case:
            row = add_mock_case(db, args.mock_case, args.access, args.case_number, args.enhed)
            print(f"Testsag {row.case_id} ({row.case_number}) med adgang for {row.access}")
        if args.bff_key_out:
            sys.path.insert(0, str(ROOT / "scripts"))
            from seed_v2_demo import ensure_bff_key

            ensure_bff_key(db, args.bff_key_out, force=False)


if __name__ == "__main__":
    main()
