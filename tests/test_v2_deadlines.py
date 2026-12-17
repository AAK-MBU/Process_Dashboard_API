"""Tidsfrist pr. deltager, filtrene "Tidsfrist overskredet" og "Mine opgaver", sortering på
sidste tidsfrist, dokumentlisten og barnets navn."""

from datetime import date, timedelta

import pytest
from sqlmodel import select

from app.models import ProcessRun, ProcessStepRun
from tests.test_v2_start_form import (
    AF,
    CASE,
    IN_A_WEEK,
    IN_TWO_WEEKS,
    PUF,
    SL,
    VALID,
    _act,
    _run,
    _start,
)
from tests.test_v2_start_form import sprog as sprog  # noqa: F401 (fixture)

DOCUMENTS = f"/api/v2/cases/sbsys/{CASE}/documents"
pytestmark = pytest.mark.usefixtures("sprog")


def _steps(session, run_id) -> list[ProcessStepRun]:
    run = session.get(ProcessRun, run_id)
    session.refresh(run)
    return sorted(run.steps, key=lambda s: s.step_index)


def _set_due(session, run_id, index, day: date) -> None:
    step = _steps(session, run_id)[index]
    step.due_date = day
    session.add(step)
    session.commit()


def _ids(client, user, az, **query) -> list[int]:
    params = "&".join(f"{k}={v}" for k, v in query.items())
    response = client.get(f"/api/v2/runs/?case_id={CASE}&{params}", headers=user(az))
    assert response.status_code == 200, response.text
    return [r["id"] for r in response.json()["items"]]


def test_each_participant_gets_their_deadline(client, user):
    run = _start(client, user, VALID).json()
    assert [s["due_date"] for s in run["steps"]] == [IN_A_WEEK, IN_TWO_WEEKS]
    assert run["deadline"] == IN_TWO_WEEKS
    assert run["overdue"] is False and [s["overdue"] for s in run["steps"]] == [False, False]


def test_deadline_in_the_past_is_rejected(client, user):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    response = _start(client, user, {**VALID, "frist_skoleleder": yesterday})
    assert response.status_code == 422
    assert "frist_skoleleder" in response.json()["extraErrors"]


def test_overdue_only_while_the_step_waits(client, user, session):
    run_id = _start(client, user, VALID).json()["id"]
    _set_due(session, run_id, 0, date.today() - timedelta(days=1))
    run = _run(client, user, AF, run_id)
    assert run["overdue"] is True and run["steps"][0]["overdue"] is True
    assert _ids(client, user, AF, overdue="true") == [run_id]
    assert _ids(client, user, AF, overdue="false", run_status="running") == []
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "godkendt"})
    run = _run(client, user, AF, run_id)
    assert run["overdue"] is False and run["steps"][0]["overdue"] is False
    assert _ids(client, user, AF, overdue="false", run_status="running") == [run_id]


def test_my_tasks_are_runs_where_a_waiting_step_is_assigned_to_me(client, user):
    run_id = _start(client, user, VALID).json()["id"]
    assert _ids(client, user, SL, my_tasks="true") == [run_id]
    assert _ids(client, user, AF, my_tasks="true") == []
    assert _ids(client, user, PUF, my_tasks="true") == []
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "godkendt"})
    assert _ids(client, user, SL, my_tasks="true") == []
    assert _ids(client, user, PUF, my_tasks="true") == [run_id]  # via PUF-gruppen


def test_counts_use_the_new_filters(client, user, session):
    first = _start(client, user, VALID).json()["id"]
    _start(client, user, VALID)
    _set_due(session, first, 0, date.today() - timedelta(days=3))
    body = {
        "filters": {"case_id": CASE},
        "buckets": {
            "i_gang": {"run_status": "running", "overdue": False},
            "overskredet": {"overdue": True},
            "mine": {"my_tasks": True},
        },
    }
    counts = client.post("/api/v2/runs/counts", json=body, headers=user(SL)).json()
    assert counts == {"i_gang": 1, "overskredet": 1, "mine": 2}


def test_sort_by_deadline(client, user, session):
    late = _start(client, user, VALID).json()["id"]
    early = _start(client, user, VALID).json()["id"]
    _set_due(session, early, 1, date.today() + timedelta(days=8))
    assert _ids(client, user, AF, order_by="deadline", sort_direction="asc") == [early, late]
    assert _ids(client, user, AF, order_by="deadline", sort_direction="desc") == [late, early]


def test_documents_need_case_access(client, user):
    documents = client.get(DOCUMENTS, headers=user(AF)).json()["documents"]
    assert documents[0] == {
        "id": f"{CASE}-D1",
        "title": "Henvisning til sprogvurdering",
        "date": "2026-11-28",
    }
    assert client.get(DOCUMENTS, headers=user(PUF)).status_code == 404


def test_only_documents_on_the_case_can_be_chosen(client, user, session):
    response = _start(client, user, {**VALID, "dokumenter": ["andet-D1"]})
    assert response.status_code == 422
    assert response.json()["extraErrors"] == {
        "dokumenter": {"__errors": ["Vælg dokumenter fra sagen."]}
    }
    assert session.exec(select(ProcessRun)).all() == []
    response = _start(client, user, {**VALID, "dokumenter": []})
    assert response.status_code == 422 and "dokumenter" in response.json()["extraErrors"]


def test_child_name_is_on_the_case_and_the_run(client, user):
    page = client.put(f"/api/v2/cases/sbsys/{CASE}", headers=user(AF)).json()
    assert page["case"]["navn"] == "Emma Testbarn"
    run = _start(client, user, VALID).json()
    assert run["meta"]["navn"] == "Emma Testbarn"


def test_v1_step_runs_have_no_due_date(client, keys, user):
    from tests.conftest import headers

    run_id = _start(client, user, VALID).json()["id"]
    response = client.get(f"/api/v1/runs/{run_id}", headers=headers(keys["admin"]))
    assert response.status_code == 200
    assert "due_date" not in str(response.json())
