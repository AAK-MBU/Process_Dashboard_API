"""Sagslisten, sagssiden og start af workflows (kontraktens afsnit 4–5)."""

import pytest
from sqlalchemy import func
from sqlmodel import select

from app.core.config import settings
from app.integrations.case_system import CaseSystemError, TestDataCaseSystemClient
from app.integrations.spiff import SpiffClient, get_spiff_client
from app.main import app
from app.models import Case, CasePrincipal, PrincipalType, ProcessRun
from app.services.case_service import CaseService
from tests.seed_helpers import seed_v2_demo


@pytest.fixture()
def seeded(session):
    seed_v2_demo.seed(session)


def _case_count(session, case_id: str) -> int:
    return session.exec(select(func.count()).select_from(Case).where(Case.case_id == case_id)).one()


def test_list_cases_includes_cases_without_runs(client, user, seeded):
    response = client.get("/api/v2/cases?size=100", headers=user("az90002"))
    assert response.status_code == 200, response.text
    body = response.json()
    numbers = {c["case_number"]: c for c in body["items"]}
    assert set(numbers) == {f"SBSYS-26-B{p}0{n}" for p in (1, 2) for n in (1, 2, 3)} | {
        "SBSYS-26-B801"
    }
    assert numbers["SBSYS-26-B801"]["run_count"] == 0
    assert numbers["SBSYS-26-B801"]["latest_status"] is None
    assert numbers["SBSYS-26-B101"]["run_count"] == 1
    assert numbers["SBSYS-26-B101"]["latest_status"] == "running"
    assert numbers["SBSYS-26-B101"]["enhed"] == "Skole B"
    assert body["items"][-1]["case_number"] == "SBSYS-26-B801"  # uden kørsler sidst


def test_list_cases_filters(client, user, seeded):
    def numbers(query: str, az: str = "az90012") -> list[str]:
        response = client.get(f"/api/v2/cases?size=100&{query}", headers=user(az))
        assert response.status_code == 200, response.text
        return sorted(c["case_number"] for c in response.json()["items"])

    assert numbers("enhed=Dagtilbud%20%C3%98st") == ["SBSYS-26-E201", "SBSYS-26-E202"]
    assert numbers("q=D20") == ["SBSYS-26-D201", "SBSYS-26-D202", "SBSYS-26-D203"]
    assert numbers("run_status=failed&enhed=Skole%20C") == ["SBSYS-26-C102", "SBSYS-26-C203"]
    # PUF er kun deltager på kørsler og ser ingen sager
    assert numbers("", az="az90021") == []
    assert client.get("/api/v2/cases?run_status=x", headers=user("az1")).status_code == 400
    paged = client.get("/api/v2/cases?size=5&page=2", headers=user("az90012")).json()
    assert paged["total"] == 14 and paged["page"] == 2 and len(paged["items"]) == 5


def test_case_page_for_known_case(client, user, seeded):
    response = client.put("/api/v2/cases/sbsys/261101", headers=user("az90001"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["case"]["case_number"] == "SBSYS-26-A101"
    assert body["case"]["run_count"] == 1
    assert [r["meta"]["case_number"] for r in body["runs"]] == ["SBSYS-26-A101"]
    assert body["runs"][0]["access"]["sources"] == ["case", "participant"]
    assert sorted(w["key"] for w in body["workflows"]) == ["godkendelsesflow", "sprog-plus"]
    assert set(body["workflows"][0]) == {"key", "label", "process_id"}


def test_case_page_404_without_access(client, user, seeded):
    assert client.put("/api/v2/cases/sbsys/261101", headers=user("az90002")).status_code == 404
    assert client.put("/api/v2/cases/sbsys/999999", headers=user("az90001")).status_code == 404
    assert client.put("/api/v2/cases/kmd/261101", headers=user("az90001")).status_code == 404


def test_participant_sees_the_run_but_not_the_case(client, user, seeded):
    assert client.put("/api/v2/cases/sbsys/262103", headers=user("az90021")).status_code == 404
    run_ids = client.get("/api/v2/me/access", headers=user("az90021")).json()["participant_runs"]
    assert run_ids
    run = client.get(f"/api/v2/runs/{run_ids[0]}", headers=user("az90021"))
    assert run.status_code == 200
    assert run.json()["access"]["sources"] == ["participant"]


def test_first_visit_creates_case_and_access_once(client, user, session, seeded):
    assert _case_count(session, "261901") == 0
    first = client.put("/api/v2/cases/sbsys/261901", headers=user("az90001"))
    assert first.status_code == 200, first.text
    assert first.json()["case"] == {
        "case_system": "sbsys",
        "case_id": "261901",
        "case_number": "SBSYS-26-A901",
        "enhed": "Skole A",
        "navn": None,
        "run_count": 0,
        "latest_status": None,
        "latest_run_at": None,
    }
    assert first.json()["runs"] == []
    rows = session.exec(select(CasePrincipal).where(CasePrincipal.case_id == "261901")).all()
    assert sorted((r.principal_type, r.principal) for r in rows) == [
        (PrincipalType.GROUP, "sg-af-1"),
        (PrincipalType.USER, "az90001"),
    ]
    again = client.put("/api/v2/cases/sbsys/261901", headers=user("az90011"))  # via gruppe
    assert again.status_code == 200
    assert again.json()["case"] == first.json()["case"]
    assert _case_count(session, "261901") == 1
    session.expire_all()
    assert session.exec(select(Case).where(Case.case_id == "261901")).one().created_by == "az90001"


def test_first_visit_without_access_creates_nothing(client, user, session, seeded):
    response = client.put("/api/v2/cases/sbsys/262901", headers=user("az90001"))  # Skole B
    assert response.status_code == 404
    assert _case_count(session, "262901") == 0
    assert session.exec(select(CasePrincipal).where(CasePrincipal.case_id == "262901")).all() == []


def test_case_ref_as_sagsnummer(client, user, seeded, monkeypatch):
    monkeypatch.setattr(settings, "SBSYS_CASE_REF_KIND", "sagsnummer")
    response = client.put("/api/v2/cases/sbsys/SBSYS-26-A901", headers=user("az90001"))
    assert response.status_code == 200
    assert response.json()["case"]["case_id"] == "261901"
    assert client.put("/api/v2/cases/sbsys/SBSYS-26-X1", headers=user("az1")).status_code == 404


def test_case_system_failure_is_502(client, user, seeded, monkeypatch):
    def boom(self, case_id):
        raise CaseSystemError("down")

    monkeypatch.setattr(TestDataCaseSystemClient, "get_principals", boom)
    assert client.put("/api/v2/cases/sbsys/261901", headers=user("az90001")).status_code == 502


def test_concurrent_creation_uses_the_winning_row(session, seeded, monkeypatch):
    """Vinder en anden forespørgsel kapløbet, giver det unikke indeks IntegrityError, og
    den eksisterende række bruges."""
    service = CaseService(session)
    winner = service.open_case("sbsys", "261901", "az90001")
    original = CaseService._find_case
    calls = {"n": 0}

    def stale_then_real(self, case_system, case_id):
        calls["n"] += 1
        return None if calls["n"] == 1 else original(self, case_system, case_id)

    monkeypatch.setattr(CaseService, "_find_case", stale_then_real)
    loser = CaseService(session).open_case("sbsys", "261901", "az90011")
    assert loser.id == winner.id
    assert _case_count(session, "261901") == 1


# --- Start af workflows -------------------------------------------------------------


def test_start_run_creates_run_with_spiff_instance(client, user, session, seeded, spiff):
    client.put("/api/v2/cases/sbsys/261901", headers=user("az90001"))
    response = client.post(
        "/api/v2/cases/sbsys/261901/runs",
        json={"workflow": "godkendelsesflow"},
        headers=user("az90001"),
    )
    assert response.status_code == 201, response.text
    run = response.json()
    assert (run["case_system"], run["case_id"]) == ("sbsys", "261901")
    assert run["meta"]["enhed"] == "Skole A"
    assert run["meta"]["case_number"] == "SBSYS-26-A901"
    assert run["process_name"] == "Godkendelsesflow"
    assert run["status"] == "running"
    assert [s["status"] for s in run["steps"]] == [
        "action_required",
        "pending",
        "pending",
        "pending",
        "pending",
    ]
    action = run["steps"][0]["action_element"]
    assert action["title"] == "Anmodning oprettet"  # stepets navn; lister kalder ikke Spiff
    assert action["actions"][0]["label"] == "Åbn opgave"
    assert action["actions"][0]["expects"] == "view"
    assert run["started_by"] == "az90001"
    assert "started_by" not in run["meta"]
    stored = session.get(ProcessRun, run["id"])
    assert stored.spiff_instance_id
    assert stored.started_by == "az90001"
    page = client.put("/api/v2/cases/sbsys/261901", headers=user("az90011")).json()
    assert page["case"]["run_count"] == 1 and page["case"]["latest_status"] == "running"


def test_start_run_errors(client, user, session, seeded, spiff):
    path = "/api/v2/cases/sbsys/261101/runs"
    bad = client.post(path, json={"workflow": "nope"}, headers=user("az90001"))
    assert bad.status_code == 400
    hidden = client.post(path, json={"workflow": "sprog-plus"}, headers=user("az90002"))
    assert hidden.status_code == 404
    unknown_case = client.post(
        "/api/v2/cases/sbsys/261901/runs", json={"workflow": "sprog-plus"}, headers=user("az90001")
    )
    assert unknown_case.status_code == 404  # sagen er ikke åbnet endnu


def test_start_run_rolls_back_when_spiff_fails(client, user, session, seeded):
    app.dependency_overrides[get_spiff_client] = lambda: SpiffClient("http://127.0.0.1:9")
    try:
        before = session.exec(select(func.count()).select_from(ProcessRun)).one()
        response = client.post(
            "/api/v2/cases/sbsys/261101/runs",
            json={"workflow": "sprog-plus"},
            headers=user("az90001"),
        )
        assert response.status_code == 502
        assert session.exec(select(func.count()).select_from(ProcessRun)).one() == before
    finally:
        app.dependency_overrides.pop(get_spiff_client, None)
