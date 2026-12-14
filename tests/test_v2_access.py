"""Adgangsfilteret i /api/v2: sagsadgang ELLER aktiv deltager (kontraktens afsnit 2)."""

from datetime import UTC, datetime, timedelta

OVERVIEW = "/api/v2/runs/overview"


def _naive_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _ids(response) -> set[int]:
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


def test_no_access_gives_empty_page(client, user, world):
    world.run("e1", case="S-1")
    response = client.get(OVERVIEW, headers=user("az1"))
    assert _ids(response) == set()
    assert response.json()["total"] == 0


def test_case_access(client, user, world):
    visible = world.run("e1", case="S-1")
    world.run("e2", case="S-2")
    world.run("e3")  # uden sag
    world.case_access("az1", "S-1")

    response = client.get(OVERVIEW, headers=user("AZ1"))  # casing normaliseres
    assert _ids(response) == {visible}
    item = response.json()["items"][0]
    assert (item["case_system"], item["case_id"]) == ("sbsys", "S-1")
    assert item["access"] == {"sources": ["case"]}


def test_case_access_is_per_case_system(client, user, world, session):
    run = world.run("e1", case="S-1")
    from app.models import CasePrincipal, PrincipalType

    session.add(
        CasePrincipal(
            case_system="other", case_id="S-1", principal_type=PrincipalType.USER, principal="az1"
        )
    )
    session.commit()
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == set()
    world.case_access("az1", "S-1")
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {run}


def test_same_case_on_several_runs(client, user, world):
    a = world.run("e1", case="S-1")
    b = world.run("e2", case="S-1")
    world.case_access("az1", "S-1")
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {a, b}


def test_participant_access_without_case(client, user, world):
    run = world.run("e1")
    world.participant(run, "az2", step_id=world.steps[1].id)
    response = client.get(OVERVIEW, headers=user("az2"))
    assert _ids(response) == {run}
    assert response.json()["items"][0]["access"] == {"sources": ["participant"]}


def test_or_logic_and_both_sources(client, user, world):
    via_case = world.run("e1", case="S-1")
    via_participant = world.run("e2", case="S-2")
    both = world.run("e3", case="S-3")
    world.run("e4", case="S-4")
    world.case_access("az1", "S-1")
    world.case_access("az1", "S-3")
    world.participant(via_participant, "az1")
    world.participant(both, "az1")
    response = client.get(OVERVIEW, headers=user("az1"))
    assert _ids(response) == {via_case, via_participant, both}
    sources = {i["id"]: i["access"]["sources"] for i in response.json()["items"]}
    assert sources[both] == ["case", "participant"]


def test_participant_validity_window(client, user, world):
    now = _naive_now()
    active = world.run("e1")
    expired = world.run("e2")
    future = world.run("e3")
    world.participant(active, "az1", valid_from=now - timedelta(days=1))
    world.participant(expired, "az1", valid_to=now - timedelta(minutes=1))
    world.participant(future, "az1", valid_from=now + timedelta(days=1))
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {active}


def test_soft_deleted_runs_are_hidden(client, user, world):
    run = world.run("e1", case="S-1")
    world.case_access("az1", "S-1")
    world.delete_run(run)
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == set()
    assert client.get(f"/api/v2/runs/{run}", headers=user("az1")).status_code == 404


def test_total_counts_only_visible_runs(client, user, world):
    for n in range(5):
        world.run(f"v{n}", case="S-1")
    for n in range(7):
        world.run(f"h{n}", case="S-2")
    world.case_access("az1", "S-1")
    body = client.get(OVERVIEW + "?size=2", headers=user("az1")).json()
    assert body["total"] == 5 and body["pages"] == 3 and len(body["items"]) == 2


def test_get_run_404_when_invisible_or_missing(client, user, world):
    run = world.run("e1", case="S-1")
    assert client.get(f"/api/v2/runs/{run}", headers=user("az1")).status_code == 404
    assert client.get("/api/v2/runs/9999", headers=user("az1")).status_code == 404
    world.case_access("az1", "S-1")
    response = client.get(f"/api/v2/runs/{run}", headers=user("az1"))
    assert response.status_code == 200
    assert len(response.json()["steps"]) == 3


def test_me_access(client, user, world):
    a = world.run("e1", case="S-1")
    b = world.run("e2")
    world.case_access("az1", "S-1")
    world.case_access("az1", "S-9")
    world.participant(b, "az1")
    body = client.get("/api/v2/me/access", headers=user("az1")).json()
    assert body == {
        "az_ident": "az1",
        "groups": [],
        "cases": [
            {"case_system": "sbsys", "case_id": "S-1"},
            {"case_system": "sbsys", "case_id": "S-9"},
        ],
        "participant_runs": [b],
        "visible_run_count": 2,
    }
    assert a != b
