"""Demo-seedet: hver testbruger ser præcis de kørsler, adgangsmodellen tegner op."""

import importlib.util
from pathlib import Path

from sqlmodel import select

from app.models import ProcessRun, ProcessRunParticipant, StepRunStatus
from tests.conftest import headers

_SPEC = importlib.util.spec_from_file_location(
    "seed_v2_demo", Path(__file__).resolve().parent.parent / "scripts" / "seed_v2_demo.py"
)
seed_v2_demo = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed_v2_demo)


def _school(letter: str) -> list[str]:
    return [f"SBSYS-26-{letter}{p}{n:02d}" for p in (1, 2) for n in (1, 2, 3)]


EXPECTED = {
    "Skoleleder 1": _school("A"),
    "Skoleleder 2": _school("B"),
    "Skoleleder 3": _school("C"),
    "Skoleleder 4": _school("D"),
    "AF-medarbejder 1": _school("A") + _school("B"),
    "AF-medarbejder 2": _school("C") + _school("D"),
    "PUF-medarbejder 1": ["SBSYS-26-B103", "SBSYS-26-C101", "SBSYS-26-D201"],
    "PUF-medarbejder 2": ["SBSYS-26-A203", "SBSYS-26-B203", "SBSYS-26-C201", "SBSYS-26-D201"],
}


def test_seed_visibility_per_persona(session):
    created = seed_v2_demo.seed(session)

    assert len(created) == 24
    visible = seed_v2_demo.visible_cases(session, created)
    assert {k: sorted(v) for k, v in visible.items()} == {k: sorted(v) for k, v in EXPECTED.items()}


def test_every_run_has_case_and_step_executors(session):
    created = seed_v2_demo.seed(session)

    runs = session.exec(select(ProcessRun).where(ProcessRun.id.in_([r.run_id for r in created])))
    for run in runs:
        assert run.sbsys_case_id
        rows = session.exec(
            select(ProcessRunParticipant).where(ProcessRunParticipant.run_id == run.id)
        ).all()
        assert len(rows) >= 2
        assert all(row.step_id is not None and row.access == "act" for row in rows)
    statuses = {s.status for r in session.exec(select(ProcessRun)).all() for s in r.steps}
    assert StepRunStatus.FAILED in statuses and StepRunStatus.RUNNING in statuses


def test_seed_is_skipped_when_present_and_reset_recreates(session):
    first = seed_v2_demo.seed(session)
    assert seed_v2_demo.seed(session) == []

    seed_v2_demo.reset(session)
    assert session.exec(select(ProcessRun)).all() == []
    again = seed_v2_demo.seed(session)
    assert len(again) == len(first)


def test_overview_for_puf_shows_only_assigned_runs(client, session, keys):
    seed_v2_demo.seed(session)

    response = client.get("/api/v2/runs/overview", headers=headers(keys["user"], "az90021"))
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert sorted(item["sbsys_case_id"] for item in body["items"]) == EXPECTED["PUF-medarbejder 1"]
    assert all(item["access"]["sources"] == ["participant"] for item in body["items"])


def test_expected_visibility_matches_facit():
    """Facit, som demo-siden viser, er det samme som testens forventning."""
    assert seed_v2_demo.expected_visibility() == {k: sorted(v) for k, v in EXPECTED.items()}
