"""Admin-vedligeholdelse i /api/v2: sagskobling, deltagere, sagsadgang, testdata, workflowtyper."""

import pytest

from tests.conftest import headers


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("put", "/api/v2/runs/{run}/case", {"case_system": "sbsys", "case_id": "S-1"}),
        ("get", "/api/v2/runs/{run}/case", None),
        ("delete", "/api/v2/runs/{run}/case", None),
        ("get", "/api/v2/runs/{run}/participants", None),
        ("post", "/api/v2/runs/{run}/participants", {"principal": "az1"}),
        ("delete", "/api/v2/runs/{run}/participants/1", None),
        ("get", "/api/v2/admin/case-principals", None),
        (
            "post",
            "/api/v2/admin/case-principals",
            {"case_system": "s", "case_id": "1", "principal": "a"},
        ),
        ("delete", "/api/v2/admin/case-principals?case_system=s&case_id=1&principal=a", None),
        ("get", "/api/v2/admin/mock-groups", None),
        ("put", "/api/v2/admin/mock-groups", {"group_key": "g", "members": []}),
        (
            "put",
            "/api/v2/admin/mock-cases",
            {"case_system": "s", "case_id": "1", "case_number": "n"},
        ),
        ("get", "/api/v2/admin/workflow-types", None),
    ],
)
@pytest.mark.parametrize("role", ["user", "bff"])
def test_admin_endpoints_reject_other_roles(client, keys, world, method, path, body, role):
    run = world.run("e1")
    kwargs = {"headers": headers(keys[role], "az1")}
    if body is not None:
        kwargs["json"] = body
    assert client.request(method.upper(), path.format(run=run), **kwargs).status_code == 403


def test_case_link_lifecycle(client, keys, world, user):
    run = world.run("e1")
    admin = headers(keys["admin"])
    assert client.get(f"/api/v2/runs/{run}/case", headers=admin).status_code == 404
    put = client.put(
        f"/api/v2/runs/{run}/case", json={"case_system": "sbsys", "case_id": " S-1 "}, headers=admin
    )
    assert put.json() == {"run_id": run, "case_system": "sbsys", "case_id": "S-1"}
    client.post(
        "/api/v2/admin/case-principals",
        json={"case_system": "sbsys", "case_id": "S-1", "principal": "AZ5"},
        headers=admin,
    )
    assert client.get(f"/api/v2/runs/{run}", headers=user("az5")).status_code == 200
    assert client.delete(f"/api/v2/runs/{run}/case", headers=admin).status_code == 204
    assert client.get(f"/api/v2/runs/{run}", headers=user("az5")).status_code == 404


def test_participants_lifecycle(client, keys, world, user):
    run = world.run("e1")
    admin = headers(keys["admin"])
    created = client.post(
        f"/api/v2/runs/{run}/participants",
        json={"principal": "AZ7", "step_id": world.steps[1].id, "access": "act"},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    assert created.json()["principal"] == "az7"
    assert created.json()["principal_type"] == "user"
    assert client.get(f"/api/v2/runs/{run}", headers=user("az7")).status_code == 200
    wrong_step = client.post(
        f"/api/v2/runs/{run}/participants", json={"principal": "az7", "step_id": 999}, headers=admin
    )
    assert wrong_step.status_code == 400
    pid = created.json()["id"]
    assert len(client.get(f"/api/v2/runs/{run}/participants", headers=admin).json()) == 1
    assert client.delete(f"/api/v2/runs/{run}/participants/{pid}", headers=admin).status_code == 204
    assert client.get(f"/api/v2/runs/{run}", headers=user("az7")).status_code == 404


def test_case_access_mock_cases_and_workflow_types(client, keys, world, user):
    admin = headers(keys["admin"])
    row = {"case_system": "sbsys", "case_id": "77", "principal_type": "user", "principal": "az1"}
    assert client.post("/api/v2/admin/case-principals", json=row, headers=admin).status_code == 201
    assert client.get("/api/v2/admin/case-principals?principal=AZ1", headers=admin).json() == [row]
    gone = client.delete(
        "/api/v2/admin/case-principals?case_system=sbsys&case_id=77&principal=az1", headers=admin
    )
    assert gone.status_code == 204

    mock_case = {
        "case_system": "sbsys",
        "case_id": "500",
        "case_number": "SBSYS-26-Z500",
        "enhed": "Skole Z",
        "access": ["AZ9"],
    }
    response = client.put("/api/v2/admin/mock-cases", json=mock_case, headers=admin)
    assert response.json()["access"] == ["az9"]
    workflow = {
        "key": "wf",
        "label": "Workflow",
        "case_system": "sbsys",
        "process_id": world.process.id,
        "spiff_model": "group/model",
    }
    assert (
        client.put("/api/v2/admin/workflow-types", json=workflow, headers=admin).status_code == 200
    )
    page = client.put("/api/v2/cases/sbsys/500", headers=user("az9")).json()
    assert page["case"]["enhed"] == "Skole Z"
    assert page["workflows"] == [{"key": "wf", "label": "Workflow", "process_id": world.process.id}]
    bad = {**workflow, "process_id": 999}
    assert client.put("/api/v2/admin/workflow-types", json=bad, headers=admin).status_code == 400


def test_step_meta(client, keys, world):
    admin = headers(keys["admin"])
    step = world.steps[1].id
    url = f"/api/v2/admin/steps/{step}/meta"
    assert client.get(url, headers=admin).json() == {}
    meta = {"spiff_task_spec": "Task_godkend_skoleleder", "assign_from_start_field": "skoleleder",
            "assign_group_from_start_field": "puf_gruppe"}  # fmt: skip
    assert client.put(url, json=meta, headers=admin).json() == meta
    assert client.get(url, headers=admin).json() == meta
    assert client.put(url, json={"spiff_task_spec": 5}, headers=admin).status_code == 400
    bad = {"assign_group_from_start_field": 9001}
    assert client.put(url, json=bad, headers=admin).status_code == 400
    assert client.put(url, json={}, headers=admin).json() == {}
    assert client.get("/api/v2/admin/steps/99999/meta", headers=admin).status_code == 404
    for role in ("user", "bff"):
        assert client.put(url, json=meta, headers=headers(keys[role])).status_code == 403
