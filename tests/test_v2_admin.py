"""Vedligeholdelse af sagskobling, deltagere og mock-SBSYS-adgang i /api/v2."""

import pytest

from tests.conftest import headers


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("put", "/api/v2/runs/{run}/case", {"sbsys_case_id": "S-1"}),
        ("get", "/api/v2/runs/{run}/case", None),
        ("delete", "/api/v2/runs/{run}/case", None),
        ("get", "/api/v2/runs/{run}/participants", None),
        ("post", "/api/v2/runs/{run}/participants", {"az_ident": "AZ1"}),
        ("delete", "/api/v2/runs/{run}/participants/1", None),
        ("get", "/api/v2/mock/sbsys-access", None),
        ("post", "/api/v2/mock/sbsys-access", {"az_ident": "AZ1", "sbsys_case_id": "S-1"}),
        ("delete", "/api/v2/mock/sbsys-access?az_ident=AZ1&sbsys_case_id=S-1", None),
        ("post", "/api/v2/runs/", {"entity_id": "e", "process_id": 1}),
    ],
)
def test_admin_endpoints_reject_user_key(client, keys, world, method, path, body):
    run = world.run("e1")
    kwargs = {"headers": headers(keys["user"], "AZ1")}
    if body is not None:
        kwargs["json"] = body
    response = client.request(method.upper(), path.format(run=run), **kwargs)
    assert response.status_code == 403


def test_case_mapping_lifecycle(client, keys, world):
    run = world.run("e1")
    admin = headers(keys["admin"])
    assert client.get(f"/api/v2/runs/{run}/case", headers=admin).status_code == 404

    put = client.put(f"/api/v2/runs/{run}/case", json={"sbsys_case_id": " S-1 "}, headers=admin)
    assert put.status_code == 200
    assert put.json() == {"run_id": run, "sbsys_case_id": "S-1"}

    put = client.put(f"/api/v2/runs/{run}/case", json={"sbsys_case_id": "S-2"}, headers=admin)
    assert put.json()["sbsys_case_id"] == "S-2"

    assert client.delete(f"/api/v2/runs/{run}/case", headers=admin).status_code == 204
    assert client.get(f"/api/v2/runs/{run}/case", headers=admin).status_code == 404
    assert client.delete(f"/api/v2/runs/{run}/case", headers=admin).status_code == 404
    blank = client.put(f"/api/v2/runs/{run}/case", json={"sbsys_case_id": "  "}, headers=admin)
    assert blank.status_code == 400
    assert (
        client.put(
            "/api/v2/runs/999999/case", json={"sbsys_case_id": "S-1"}, headers=admin
        ).status_code
        == 404
    )


def test_create_run_with_case_then_visible_via_mock_access(client, keys, world):
    admin = headers(keys["admin"])
    created = client.post(
        "/api/v2/runs/",
        json={"entity_id": "e1", "process_id": world.process.id, "sbsys_case_id": "S-7"},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    run = created.json()
    assert run["sbsys_case_id"] == "S-7"
    assert len(run["steps"]) == 3

    blank = client.post(
        "/api/v2/runs/",
        json={"entity_id": "e2", "process_id": world.process.id, "sbsys_case_id": " "},
        headers=admin,
    )
    assert blank.status_code == 400

    added = client.post(
        "/api/v2/mock/sbsys-access",
        json={"az_ident": "az7", "sbsys_case_id": "S-7"},
        headers=admin,
    )
    assert added.status_code == 201
    assert added.json() == {"az_ident": "AZ7", "sbsys_case_id": "S-7"}

    overview = client.get("/api/v2/runs/overview", headers=headers(keys["user"], "AZ7"))
    assert [item["id"] for item in overview.json()["items"]] == [run["id"]]

    listed = client.get("/api/v2/mock/sbsys-access?az_ident=AZ7", headers=admin)
    assert listed.json() == [{"az_ident": "AZ7", "sbsys_case_id": "S-7"}]
    removed = client.delete(
        "/api/v2/mock/sbsys-access",
        params={"az_ident": "AZ7", "sbsys_case_id": "S-7"},
        headers=admin,
    )
    assert removed.status_code == 204
    overview = client.get("/api/v2/runs/overview", headers=headers(keys["user"], "AZ7"))
    assert overview.json()["total"] == 0


def test_participant_lifecycle_and_validation(client, keys, world):
    run = world.run("e1")
    admin = headers(keys["admin"])

    created = client.post(
        f"/api/v2/runs/{run}/participants",
        json={"az_ident": "puf1", "step_id": world.steps[2].id, "access": "act"},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    participant = created.json()
    assert participant["az_ident"] == "PUF1"
    assert participant["access"] == "act"

    overview = client.get("/api/v2/runs/overview", headers=headers(keys["user"], "PUF1"))
    assert overview.json()["items"][0]["access"]["participant"] == [
        {"step_id": world.steps[2].id, "access": "act"}
    ]

    listed = client.get(f"/api/v2/runs/{run}/participants", headers=admin)
    assert [p["id"] for p in listed.json()] == [participant["id"]]

    deleted = client.delete(f"/api/v2/runs/{run}/participants/{participant['id']}", headers=admin)
    assert deleted.status_code == 204
    overview = client.get("/api/v2/runs/overview", headers=headers(keys["user"], "PUF1"))
    assert overview.json()["total"] == 0


def test_participant_step_must_belong_to_run_process(client, keys, world, session):
    from app.models import Process, ProcessStep

    other = Process(name="Andet flow")
    session.add(other)
    session.commit()
    session.refresh(other)
    foreign = ProcessStep(index=0, name="Fremmed", process_id=other.id)
    session.add(foreign)
    session.commit()
    session.refresh(foreign)

    run = world.run("e1")
    response = client.post(
        f"/api/v2/runs/{run}/participants",
        json={"az_ident": "AZ1", "step_id": foreign.id},
        headers=headers(keys["admin"]),
    )
    assert response.status_code == 400


def test_participant_invalid_period_and_az_ident(client, keys, world):
    run = world.run("e1")
    admin = headers(keys["admin"])
    bad_period = client.post(
        f"/api/v2/runs/{run}/participants",
        json={
            "az_ident": "AZ1",
            "valid_from": "2026-02-01T00:00:00Z",
            "valid_to": "2026-01-01T00:00:00Z",
        },
        headers=admin,
    )
    assert bad_period.status_code == 400
    bad_ident = client.post(
        f"/api/v2/runs/{run}/participants", json={"az_ident": "AZ 1"}, headers=admin
    )
    assert bad_ident.status_code == 400
