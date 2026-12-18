"""Fælles filtre, sortering, tællinger og facetter i /api/v2 (kontraktens afsnit 3–4)."""

import pytest
from sqlmodel import select

from app.models import Process, ProcessStep
from tests.seed_helpers import seed_v2_demo

OVERVIEW = "/api/v2/runs/overview"


@pytest.fixture()
def seeded(session):
    seed_v2_demo.seed(session)
    processes = {p.name: p.id for p in session.exec(select(Process)).all()}
    steps = {(s.process_id, s.name): s.id for s in session.exec(select(ProcessStep)).all()}
    return processes, steps


def _cases(client, headers, query: str) -> list[str]:
    response = client.get(f"{OVERVIEW}?size=100&{query}", headers=headers)
    assert response.status_code == 200, response.text
    return [item["meta"]["case_number"] for item in response.json()["items"]]


def test_process_id_comma_list(client, user, seeded):
    processes, _ = seeded
    god, sprog = processes["Godkendelsesflow"], processes["Sprog-plus"]
    assert len(_cases(client, user("az90001"), f"process_id={god}")) == 3
    assert len(_cases(client, user("az90001"), f"process_id={god},{sprog}")) == 6
    assert client.get(f"{OVERVIEW}?process_id=1,x", headers=user("az90001")).status_code == 400


def test_step_status_filter(client, user, seeded):
    waiting = _cases(client, user("az90011"), "step_status=action_required")
    assert sorted(waiting) == ["SBSYS-26-A101", "SBSYS-26-A201", "SBSYS-26-B101", "SBSYS-26-B201"]
    failed_or_waiting = _cases(client, user("az90001"), "step_status=failed,action_required")
    assert sorted(failed_or_waiting) == [
        "SBSYS-26-A101",
        "SBSYS-26-A102",
        "SBSYS-26-A201",
        "SBSYS-26-A203",
    ]
    # v1-navne accepteres også
    assert len(_cases(client, user("az90001"), "step_status=success")) == 6
    assert client.get(f"{OVERVIEW}?step_status=bogus", headers=user("az90001")).status_code == 400


def test_run_status_meta_case_and_text_filters(client, user, seeded):
    assert sorted(_cases(client, user("az90001"), "run_status=failed")) == [
        "SBSYS-26-A102",
        "SBSYS-26-A203",
    ]
    assert len(_cases(client, user("az90011"), "meta_filter=enhed:Skole%20A")) == 6
    assert _cases(client, user("az90011"), "case_system=sbsys&case_id=261101") == ["SBSYS-26-A101"]
    assert _cases(client, user("az90011"), "case_id=261101&case_system=other") == []
    assert _cases(client, user("az90001"), "q=emma") == ["SBSYS-26-A101"]


def test_sort_by_step_status_uses_contract_order_and_missing_last(client, user, seeded):
    processes, steps = seeded
    sent = steps[(processes["Godkendelsesflow"], "Afgørelse sendt")]
    asc = _cases(client, user("az90001"), f"order_by=step:{sent}.status&sort_direction=asc")
    # n2 failed, n1 pending, n3 completed; Sprog-plus-kørsler har ikke steppet → sidst
    assert asc[:3] == ["SBSYS-26-A102", "SBSYS-26-A101", "SBSYS-26-A103"]
    assert all(c.startswith("SBSYS-26-A2") for c in asc[3:])
    desc = _cases(client, user("az90001"), f"order_by=step:{sent}.status&sort_direction=desc")
    assert desc[:3] == ["SBSYS-26-A103", "SBSYS-26-A101", "SBSYS-26-A102"]
    assert all(c.startswith("SBSYS-26-A2") for c in desc[3:])


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_sort_by_step_time_puts_steps_without_time_last(client, user, seeded, direction):
    processes, steps = seeded
    leader = steps[(processes["Godkendelsesflow"], "Godkendt af skoleleder")]
    order = _cases(
        client, user("az90001"), f"order_by=step:{leader}.started_at&sort_direction={direction}"
    )
    assert order[0] == "SBSYS-26-A101"  # kun det ventende step har started_at


def test_invalid_order_by_is_400(client, user, seeded):
    for value in ["step:x.status", "step:1.name", "nope"]:
        response = client.get(f"{OVERVIEW}?order_by={value}", headers=user("az90001"))
        assert response.status_code == 400


def test_counts(client, user, seeded):
    body = {
        "filters": {"meta_filter": ["enhed:Skole A"]},
        "buckets": {
            "alle": {},
            "venter": {"step_status": "action_required"},
            "fejlet": {"run_status": "failed"},
            "afsluttet": {"run_status": "completed"},
        },
    }
    response = client.post("/api/v2/runs/counts", json=body, headers=user("az90011"))
    assert response.status_code == 200, response.text
    assert response.json() == {"alle": 6, "venter": 2, "fejlet": 2, "afsluttet": 2}
    # PUF ser kun egne kørsler
    response = client.post(
        "/api/v2/runs/counts", json={"buckets": {"alle": {}}}, headers=user("az90021")
    )
    assert response.json() == {"alle": 3}
    bad = {"buckets": {"x": {"run_status": "nope"}}}
    assert client.post("/api/v2/runs/counts", json=bad, headers=user("az90021")).status_code == 400
    unknown = {"buckets": {"x": {"colour": "red"}}}
    response = client.post("/api/v2/runs/counts", json=unknown, headers=user("az90021"))
    assert response.status_code == 422


def test_facets(client, user, seeded):
    processes, _ = seeded
    response = client.get("/api/v2/runs/facets?field=meta.enhed", headers=user("az90012"))
    assert response.status_code == 200, response.text
    assert response.json() == [
        {"value": "Skole C", "label": "Skole C", "count": 6},
        {"value": "Skole D", "label": "Skole D", "count": 6},
        {"value": "Dagtilbud Øst", "label": "Dagtilbud Øst", "count": 2},
    ]
    response = client.get(
        "/api/v2/runs/facets?field=process_id&run_status=failed", headers=user("az90012")
    )
    by_label = {f["label"]: (f["value"], f["count"]) for f in response.json()}
    assert by_label == {
        "Godkendelsesflow": (str(processes["Godkendelsesflow"]), 2),
        "Sprog-plus": (str(processes["Sprog-plus"]), 2),
    }
    assert client.get("/api/v2/runs/facets?field=name", headers=user("az1")).status_code == 400


def test_overview_row_shape(client, user, seeded):
    item = client.get(f"{OVERVIEW}?q=emma", headers=user("az90001")).json()["items"][0]
    assert set(item) == {
        "id", "process_id", "process_name", "entity_id", "entity_name", "status",
        "started_at", "finished_at", "created_at", "meta", "case_system", "case_id", "started_by",
        "step_counts", "current_step", "outcome", "deadline", "overdue", "access",
    }  # fmt: skip
    assert item["current_step"] == {
        "index": 2,
        "total": 5,
        "name": "Godkendt af skoleleder",
        "status": "action_required",
    }
    assert item["step_counts"]["completed"] == 1
    assert item["step_counts"]["action_required"] == 1
    assert item["step_counts"]["pending"] == 3
    assert item["status"] == "running"


def test_list_runs_with_steps(client, user, seeded):
    response = client.get("/api/v2/runs/?q=emma", headers=user("az90001"))
    assert response.status_code == 200
    run = response.json()["items"][0]
    assert [s["status"] for s in run["steps"]] == [
        "completed",
        "action_required",
        "pending",
        "pending",
        "pending",
    ]
    step = run["steps"][0]
    assert step["icon"].startswith("<svg")
    assert set(step) >= {
        "id", "step_id", "step_index", "name", "status", "started_at", "finished_at",
        "can_rerun", "failure", "icon", "action_element",
    }  # fmt: skip
    assert step["action_element"] is None
