"""Demo-seedet og adgangsmatricen: hver testbruger ser præcis de kørsler, modellen tegner op."""

import pytest
from sqlmodel import select

from app.models import Case, CasePrincipal, MockCaseSystemCase, ProcessRun, WorkflowType
from tests.seed_helpers import seed_v2_demo


def _unit(letter: str, processes=(1, 2), n=(1, 2, 3)) -> list[str]:
    return [f"SBSYS-26-{letter}{p}{i:02d}" for p in processes for i in n]


DAGTILBUD = ["SBSYS-26-E201", "SBSYS-26-E202"]

EXPECTED = {
    "az90001": _unit("A"),
    "az90002": _unit("B"),
    "az90003": _unit("C"),
    "az90004": _unit("D"),
    "az90011": _unit("A") + _unit("B"),
    "az90012": _unit("C") + _unit("D") + DAGTILBUD,
    "az90021": ["SBSYS-26-B103", "SBSYS-26-C101", "SBSYS-26-D201"],
    "az90022": [
        "SBSYS-26-A203",
        "SBSYS-26-B203",
        "SBSYS-26-C201",
        "SBSYS-26-D201",
        "SBSYS-26-E201",
    ],
}


@pytest.fixture()
def seeded(session):
    return seed_v2_demo.seed(session)


def test_seed_creates_the_scenario(session, seeded):
    assert len(seeded) == 26
    runs = session.exec(select(ProcessRun)).all()
    assert all(r.case_system == "sbsys" and r.case_id and r.meta["enhed"] for r in runs)
    assert {w.key for w in session.exec(select(WorkflowType)).all()} == {
        "godkendelsesflow",
        "sprog-plus",
    }
    known = {c.case_number for c in session.exec(select(Case)).all()}
    testdata = {c.case_number for c in session.exec(select(MockCaseSystemCase)).all()}
    assert "SBSYS-26-B801" in known
    only_in_case_system = testdata - known
    assert only_in_case_system == {f"SBSYS-26-{u}901" for u in "ABCDE"}
    # PUF-medarbejdere har aldrig sagsadgang.
    pufs = session.exec(
        select(CasePrincipal).where(CasePrincipal.principal.in_(["az90021", "az90022"]))
    )
    assert pufs.all() == []
    # AF-medarbejderne står ikke selv på sagerne; de ser dem via sikkerhedsgruppen.
    af = session.exec(
        select(CasePrincipal).where(CasePrincipal.principal.in_(["az90011", "az90012"]))
    )
    assert af.all() == []


def test_expected_visibility_matches_facit():
    expected = {seed_v2_demo.PERSONAS[p]: v for p, v in seed_v2_demo.expected_visibility().items()}
    assert expected == {k: sorted(v) for k, v in EXPECTED.items()}


@pytest.mark.parametrize("az", sorted(EXPECTED))
def test_access_matrix_via_api(client, user, seeded, az):
    response = client.get("/api/v2/runs/overview?size=100", headers=user(az))
    assert response.status_code == 200
    body = response.json()
    assert sorted(i["meta"]["case_number"] for i in body["items"]) == sorted(EXPECTED[az])
    assert body["total"] == len(EXPECTED[az])
    sources = {tuple(i["access"]["sources"]) for i in body["items"]}
    if az.startswith("az9002"):
        assert sources == {("participant",)}
    else:
        assert ("case",) in sources or ("case", "participant") in sources
    me = client.get("/api/v2/me/access", headers=user(az)).json()
    assert me["visible_run_count"] == len(EXPECTED[az])


def test_seed_is_skipped_when_present_and_reset_recreates(session, seeded):
    assert seed_v2_demo.seed(session) == []
    seed_v2_demo.reset(session)
    assert session.exec(select(ProcessRun)).all() == []
    assert session.exec(select(Case)).all() == []
    assert len(seed_v2_demo.seed(session)) == len(seeded)


def test_bff_key_written_with_mode_600(session, tmp_path, client):
    out = tmp_path / "bff-key.txt"
    key = seed_v2_demo.ensure_bff_key(session, str(out), force=False)
    assert key and out.read_text().strip() == key
    assert (out.stat().st_mode & 0o777) == 0o600
    assert seed_v2_demo.ensure_bff_key(session, str(out), force=False) is None
    response = client.get("/api/v2/runs/overview", headers={"X-API-Key": key})
    assert response.status_code == 401  # nøglen er gyldig (bff), men assertion mangler


def test_seed_with_spiff_makes_waiting_tasks_openable(client, user, session, spiff):
    seed_v2_demo.seed(session, spiff)
    run = session.exec(
        select(ProcessRun).where(ProcessRun.case_id == "261101")  # Skole A, Godkendelse nr. 1
    ).one()
    assert run.spiff_instance_id
    body = client.get(f"/api/v2/runs/{run.id}", headers=user("az90001")).json()
    waiting = [s for s in body["steps"] if s["status"] == "action_required"]
    assert [s["name"] for s in waiting] == ["Godkendt af skoleleder"]
    assert waiting[0]["action_element"]["actions"][0]["label"] == "Åbn opgave"
