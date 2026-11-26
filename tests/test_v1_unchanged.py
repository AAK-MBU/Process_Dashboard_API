"""Røgtest af /api/v1: samme svarformer som i 2.18.0, kun nye filtre er tilføjet."""

from tests.conftest import headers

RUN_KEYS = {
    "meta", "entity_id", "entity_name", "status", "started_at", "finished_at", "process_id",
    "is_neutralized", "id", "deleted_at", "steps",
}  # fmt: skip
STEP_RUN_KEYS = {
    "status", "started_at", "finished_at", "failure", "run_id", "step_id", "step_index",
    "last_modified_by", "can_rerun", "rerun_config", "rerun_count", "max_reruns", "id",
    "created_at", "updated_at",
}  # fmt: skip
OVERVIEW_KEYS = {
    "id", "process_id", "process_name", "entity_id", "entity_name", "status", "meta",
    "started_at", "finished_at", "duration_seconds", "created_at", "updated_at",
    "is_neutralized", "deleted_at", "scheduled_deletion_at", "step_count",
    "failed_step_count", "failed_steps",
}  # fmt: skip


def test_v1_process_run_lifecycle(client, keys, session):
    admin = headers(keys["admin"])
    process = client.post(
        "/api/v1/processes/", json={"name": "Robot", "meta": {}}, headers=admin
    ).json()
    for index, name in enumerate(["Hent", "Behandl"]):
        response = client.post(
            "/api/v1/steps/",
            json={"process_id": process["id"], "index": index, "name": name},
            headers=admin,
        )
        assert response.status_code in (200, 201), response.text
        assert "meta" not in response.json()

    created = client.post(
        "/api/v1/runs/",
        json={"process_id": process["id"], "entity_id": "0101-0000", "meta": {"x": "1"}},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    run = created.json()
    assert set(run) == RUN_KEYS
    assert set(run["steps"][0]) == STEP_RUN_KEYS

    for step in run["steps"]:
        response = client.patch(
            f"/api/v1/step-runs/{step['id']}", json={"status": "success"}, headers=admin
        )
        assert response.status_code == 200, response.text
    got = client.get(f"/api/v1/runs/{run['id']}", headers=headers(keys["user"])).json()
    assert got["status"] == "completed"
    assert set(got) == RUN_KEYS

    overview = client.get("/api/v1/runs/overview", headers=headers(keys["user"])).json()
    assert set(overview["items"][0]) == OVERVIEW_KEYS
    listed = client.get("/api/v1/runs/", headers=headers(keys["user"])).json()
    assert set(listed["items"][0]) == RUN_KEYS


def test_v1_case_filters_are_additive(client, keys, world):
    a = world.run("e1", case="S-1")
    world.run("e2", case="S-2")
    world.run("e3")
    user_key = headers(keys["user"])
    response = client.get("/api/v1/runs/?case_system=sbsys&case_id=S-1", headers=user_key)
    assert [r["id"] for r in response.json()["items"]] == [a]
    assert client.get("/api/v1/runs/", headers=user_key).json()["total"] == 3
    response = client.get("/api/v1/runs/overview?order_by=case_id", headers=user_key)
    assert response.status_code == 200


def test_v1_does_not_require_assertion(client, keys, world):
    world.run("e1")
    for role in ("user", "bff", "admin"):
        assert client.get("/api/v1/runs/", headers=headers(keys[role])).status_code == 200
