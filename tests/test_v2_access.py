"""Adgangsfilteret i /api/v2: SBSYS-adgang ELLER aktiv deltager."""

from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import headers

OVERVIEW = "/api/v2/runs/overview"


def _naive_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _ids(response) -> set[int]:
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


@pytest.mark.parametrize("az", [None, "", "   "])
def test_missing_az_ident_is_400(client, keys, az):
    response = client.get(OVERVIEW, headers=headers(keys["user"], az))
    assert response.status_code == 400
    assert "X-AZ-Ident" in response.json()["detail"]


@pytest.mark.parametrize("az", ["AZ 123", "AZ'1", "x" * 51])
def test_invalid_az_ident_is_400(client, keys, az):
    response = client.get(OVERVIEW, headers=headers(keys["user"], az))
    assert response.status_code == 400


def test_api_key_still_required(client):
    response = client.get(OVERVIEW, headers={"X-AZ-Ident": "AZ1"})
    assert response.status_code in (401, 403)


def test_no_access_gives_empty_page(client, keys, world):
    world.run("e1", case="S-1")
    response = client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))
    assert _ids(response) == set()
    assert response.json()["total"] == 0


def test_sbsys_access(client, keys, world):
    visible = world.run("e1", case="S-1")
    world.run("e2", case="S-2")
    world.run("e3")  # uden sag
    world.sbsys("AZ1", "S-1")

    response = client.get(OVERVIEW, headers=headers(keys["user"], "az1"))  # casing normaliseres
    assert _ids(response) == {visible}
    item = response.json()["items"][0]
    assert item["sbsys_case_id"] == "S-1"
    assert item["access"]["sources"] == ["sbsys"]
    assert item["access"]["participant"] == []


def test_same_case_on_several_runs(client, keys, world):
    a = world.run("e1", case="S-1")
    b = world.run("e2", case="S-1")
    world.sbsys("AZ1", "S-1")
    assert _ids(client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))) == {a, b}


def test_participant_access_without_case(client, keys, world):
    run = world.run("e1")  # ingen sag endnu
    world.participant(run, "AZ2", step_id=world.steps[1].id)

    response = client.get(OVERVIEW, headers=headers(keys["user"], "AZ2"))
    assert _ids(response) == {run}
    access = response.json()["items"][0]["access"]
    assert access["sources"] == ["participant"]
    assert access["participant"] == [{"step_id": world.steps[1].id, "access": "view"}]


def test_or_logic(client, keys, world):
    via_case = world.run("e1", case="S-1")
    via_participant = world.run("e2", case="S-2")
    via_both = world.run("e3", case="S-3")
    world.run("e4", case="S-4")  # ingen adgang
    world.sbsys("AZ1", "S-1")
    world.sbsys("AZ1", "S-3")
    world.participant(via_participant, "AZ1")
    world.participant(via_both, "AZ1")

    response = client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))
    assert _ids(response) == {via_case, via_participant, via_both}
    sources = {item["id"]: item["access"]["sources"] for item in response.json()["items"]}
    assert sources[via_case] == ["sbsys"]
    assert sources[via_participant] == ["participant"]
    assert sources[via_both] == ["sbsys", "participant"]


def test_expired_and_future_participants_give_no_access(client, keys, world):
    expired = world.run("e1")
    future = world.run("e2")
    active = world.run("e3")
    now = _naive_now()
    world.participant(expired, "AZ1", valid_to=now - timedelta(hours=1))
    world.participant(future, "AZ1", valid_from=now + timedelta(hours=1))
    world.participant(
        active, "AZ1", valid_from=now - timedelta(days=1), valid_to=now + timedelta(days=1)
    )
    assert _ids(client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))) == {active}


def test_other_users_participation_does_not_leak(client, keys, world):
    run = world.run("e1")
    world.participant(run, "AZ2")
    assert _ids(client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))) == set()


def test_pagination_total_counts_only_accessible_runs(client, keys, world):
    allowed = [world.run(f"a{i}", case=f"S-{i}") for i in range(5)]
    for i in range(7):
        world.run(f"x{i}", case=f"X-{i}")
    for i in range(5):
        world.sbsys("AZ1", f"S-{i}")

    first = client.get(
        OVERVIEW, params={"size": 2, "page": 1}, headers=headers(keys["user"], "AZ1")
    )
    body = first.json()
    assert body["total"] == 5
    assert body["pages"] == 3
    seen = set()
    for page in (1, 2, 3):
        seen |= _ids(
            client.get(
                OVERVIEW, params={"size": 2, "page": page}, headers=headers(keys["user"], "AZ1")
            )
        )
    assert seen == set(allowed)


def test_filters_combine_with_access(client, keys, world):
    a = world.run("e1", case="S-1")
    world.run("e2", case="S-2")
    world.sbsys("AZ1", "S-1")
    world.sbsys("AZ1", "S-2")
    response = client.get(
        OVERVIEW, params={"entity_id": "e1"}, headers=headers(keys["user"], "AZ1")
    )
    assert _ids(response) == {a}


def test_soft_deleted_run_is_hidden(client, keys, world):
    run = world.run("e1", case="S-1")
    world.sbsys("AZ1", "S-1")
    world.delete_run(run)
    assert _ids(client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))) == set()
    assert (
        client.get(f"/api/v2/runs/{run}", headers=headers(keys["user"], "AZ1")).status_code == 404
    )


def test_get_run_requires_access(client, keys, world):
    run = world.run("e1", case="S-1")
    world.sbsys("AZ1", "S-1")

    ok = client.get(f"/api/v2/runs/{run}", headers=headers(keys["user"], "AZ1"))
    assert ok.status_code == 200
    body = ok.json()
    assert body["sbsys_case_id"] == "S-1"
    assert body["access"]["sources"] == ["sbsys"]
    assert len(body["steps"]) == 3

    denied = client.get(f"/api/v2/runs/{run}", headers=headers(keys["user"], "AZ2"))
    missing = client.get("/api/v2/runs/999999", headers=headers(keys["user"], "AZ2"))
    assert denied.status_code == missing.status_code == 404
    assert denied.json() == missing.json()  # afslører ikke, at kørslen findes


def test_me_access(client, keys, world):
    a = world.run("e1", case="S-1")
    b = world.run("e2")
    world.sbsys("AZ1", "S-1")
    world.sbsys("AZ1", "S-9")
    world.participant(b, "AZ1")
    response = client.get("/api/v2/me/access", headers=headers(keys["user"], "AZ1"))
    assert response.status_code == 200
    assert response.json() == {
        "az_ident": "AZ1",
        "sbsys_case_ids": ["S-1", "S-9"],
        "participant_run_ids": [b],
        "accessible_run_count": 2,
    }
    assert a != b


def test_v1_is_not_filtered(client, keys, world):
    world.run("e1", case="S-1")
    world.run("e2")
    response = client.get("/api/v1/runs/overview", headers=headers(keys["user"]))
    assert response.status_code == 200
    assert response.json()["total"] == 2


def test_run_without_case_only_visible_via_participant(client, keys, world):
    no_case = world.run("e1")
    world.run("e2", case="S-1")
    world.sbsys("AZ1", "S-1")
    world.sbsys("AZ1", "")  # en tom sag i adgangstabellen må ikke matche kørsler uden sag
    world.sbsys("AZ2", "S-1")

    assert no_case not in _ids(client.get(OVERVIEW, headers=headers(keys["user"], "AZ1")))
    world.participant(no_case, "AZ1")
    response = client.get(OVERVIEW, headers=headers(keys["user"], "AZ1"))
    assert no_case in _ids(response)
    row = next(item for item in response.json()["items"] if item["id"] == no_case)
    assert row["sbsys_case_id"] is None
    assert row["access"]["sources"] == ["participant"]


def test_filter_on_sbsys_case_id(client, keys, world):
    a = world.run("e1", case="S-1")
    b = world.run("e2", case="S-1")
    world.run("e3", case="S-2")
    world.sbsys("AZ1", "S-1")
    world.sbsys("AZ1", "S-2")
    response = client.get(
        OVERVIEW, params={"sbsys_case_id": "S-1"}, headers=headers(keys["user"], "AZ1")
    )
    assert _ids(response) == {a, b}
    assert response.json()["total"] == 2


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_sort_on_sbsys_case_id(client, keys, world, direction):
    for case in ["S-2", "S-3", "S-1"]:
        world.run(f"e-{case}", case=case)
        world.sbsys("AZ1", case)
    response = client.get(
        OVERVIEW,
        params={"order_by": "sbsys_case_id", "sort_direction": direction},
        headers=headers(keys["user"], "AZ1"),
    )
    cases = [item["sbsys_case_id"] for item in response.json()["items"]]
    assert cases == sorted(cases, reverse=direction == "desc")


def test_v1_returns_and_filters_sbsys_case_id(client, keys, world):
    a = world.run("e1", case="S-1")
    world.run("e2")
    v1 = headers(keys["user"])
    overview = client.get("/api/v1/runs/overview", params={"sbsys_case_id": "S-1"}, headers=v1)
    assert [item["id"] for item in overview.json()["items"]] == [a]
    assert overview.json()["items"][0]["sbsys_case_id"] == "S-1"
    listed = client.get("/api/v1/runs/", params={"sbsys_case_id": "S-1"}, headers=v1)
    assert [item["id"] for item in listed.json()["items"]] == [a]
    assert client.get(f"/api/v1/runs/{a}", headers=v1).json()["sbsys_case_id"] == "S-1"
