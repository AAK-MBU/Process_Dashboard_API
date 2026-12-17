"""Startformular fra Spiff, start med formulardata, tildeling fra startformularen og
Sprog+-forløbet mod mock-Spiff."""

from datetime import date, timedelta

import mock_spiff.app as mock_spiff_app
import pytest
from sqlmodel import select

from app.core.config import settings
from app.integrations.spiff import SpiffClient
from app.models import (
    ParticipantAccess,
    PrincipalType,
    ProcessRun,
    ProcessRunParticipant,
    ProcessStep,
    WorkflowType,
)
from app.services import form_cache
from tests.conftest import headers

CASE = "770001"
AF, SL, PUF, OTHER = "az70001", "az70002", "az70003", "az70004"
PUF_GROUP = "9001"  # det faste gruppe-id i mockens startformular
START_FORM = f"/api/v2/cases/sbsys/{CASE}/workflows/sprog-plus/start-form"
RUNS = f"/api/v2/cases/sbsys/{CASE}/runs"
EXECUTE = "/api/v2/actions/execute"
IN_A_WEEK = (date.today() + timedelta(days=7)).isoformat()
IN_TWO_WEEKS = (date.today() + timedelta(days=14)).isoformat()
VALID = {"skoleleder": SL.upper(), "frist_skoleleder": IN_A_WEEK, "puf_gruppe": PUF_GROUP,
         "frist_puf": IN_TWO_WEEKS, "dokumenter": [f"{CASE}-D1", f"{CASE}-D3"],
         "kommentar": "Hej"}  # fmt: skip


def setup_via_admin_api(client, admin: dict) -> int:
    """Sæt Sprog+ op udelukkende via admin-endpoints, som på en hostet API.

    v1 opretter processen og dens steps; v2 sætter steps' meta, workflowtypen og testsagen.
    Returnerer processens id.
    """
    process = client.post(
        "/api/v1/processes/", json={"name": "Sprog+", "retention_months": 60}, headers=admin
    )
    assert process.status_code == 201, process.text
    process_id = process.json()["id"]
    steps = [
        ("Skoleleders godkendelse", {"spiff_task_spec": "Task_godkend_skoleleder",
                                     "assign_from_start_field": "skoleleder",
                                     "due_from_start_field": "frist_skoleleder"}),
        ("PUF-godkendelse", {"spiff_task_spec": "Task_godkend_puf",
                             "assign_group_from_start_field": "puf_gruppe",
                             "due_from_start_field": "frist_puf"}),
    ]  # fmt: skip
    for index, (name, meta) in enumerate(steps):
        step = client.post(
            "/api/v1/steps/",
            json={"process_id": process_id, "index": index, "name": name},
            headers=admin,
        )
        assert step.status_code == 201, step.text
        put = client.put(f"/api/v2/admin/steps/{step.json()['id']}/meta", json=meta, headers=admin)
        assert put.status_code == 200, put.text
    workflow = {
        "key": "sprog-plus",
        "label": "Sprog+",
        "case_system": "sbsys",
        "process_id": process_id,
        "spiff_model": "procesoverblik-workflow-test/sprog-plus",
        "spiff_message_name": "procesoverblik_sprog_plus_start",
    }
    assert (
        client.put("/api/v2/admin/workflow-types", json=workflow, headers=admin).status_code == 200
    )
    case = {
        "case_system": "sbsys",
        "case_id": CASE,
        "case_number": f"SPROG-{CASE}",
        "enhed": "Testskolen",
        "navn": "Emma Testbarn",
        "access": [AF, SL, OTHER],  # PUF har kun adgang via gruppen
    }
    group = {"group_key": PUF_GROUP, "members": [PUF]}
    assert client.put("/api/v2/admin/mock-groups", json=group, headers=admin).status_code == 200
    assert client.put("/api/v2/admin/mock-cases", json=case, headers=admin).status_code == 200
    return process_id


@pytest.fixture()
def sprog(client, user, keys, session, spiff):
    form_cache.clear()
    setup_via_admin_api(client, headers(keys["admin"]))
    assert client.put(f"/api/v2/cases/sbsys/{CASE}", headers=user(AF)).status_code == 200
    return session


def _start(client, user, form=None):
    body = {"workflow": "sprog-plus"}
    if form is not None:
        body["formData"] = form
    return client.post(RUNS, json=body, headers=user(AF))


def _instance(session, run_id) -> dict:
    stored = session.get(ProcessRun, run_id)
    session.refresh(stored)
    return mock_spiff_app._state["instances"][stored.spiff_instance_id]


def _run(client, user, az, run_id):
    response = client.get(f"/api/v2/runs/{run_id}", headers=user(az))
    assert response.status_code == 200, response.text
    return response.json()


def _act(client, user, az, run_id, step_index, form):
    step = _run(client, user, az, run_id)["steps"][step_index]
    ref = step["action_element"]["actions"][0]["ref"]
    view = client.post(EXECUTE, json={"ref": ref}, headers=user(az)).json()["view"]
    submit = view["actions"][0]["ref"]
    response = client.post(EXECUTE, json={"ref": submit, "formData": form}, headers=user(az))
    assert response.status_code == 200, response.text
    return response.json()


# --- Startformularen ------------------------------------------------------------------


def test_start_form_comes_from_the_message_start_event(client, user, sprog):
    body = client.get(START_FORM, headers=user(AF)).json()
    assert body["schema"]["title"] == "Start Sprog+"
    assert body["schema"]["required"] == [
        "skoleleder", "frist_skoleleder", "puf_gruppe", "frist_puf", "dokumenter"
    ]  # fmt: skip
    assert body["uiSchema"]["dokumenter"]["ui:widget"] == "sbsys-documents"


def test_start_form_is_cached_per_message(client, user, sprog, monkeypatch):
    calls = []
    original = SpiffClient.start_form
    monkeypatch.setattr(
        SpiffClient, "start_form", lambda self, m: calls.append(m) or original(self, m)
    )
    client.get(START_FORM, headers=user(AF))
    client.get(START_FORM, headers=user(AF))
    assert calls == ["procesoverblik_sprog_plus_start"]


def test_workflow_without_start_form_gives_null(client, user, session, sprog):
    workflow = session.get(WorkflowType, "sprog-plus")
    workflow.spiff_message_name = "procesoverblik/start-godkendelsesflow"
    session.add(workflow)
    session.commit()
    assert client.get(START_FORM, headers=user(AF)).json() == {"schema": None, "uiSchema": {}}


def test_start_form_needs_access_and_a_known_workflow(client, user, sprog):
    assert client.get(START_FORM, headers=user("az79999")).status_code == 404
    unknown = f"/api/v2/cases/sbsys/{CASE}/workflows/ukendt/start-form"
    assert client.get(unknown, headers=user(AF)).status_code == 400


# --- Start med formulardata -----------------------------------------------------------


def test_invalid_start_form_gives_422_and_creates_nothing(client, user, session, sprog):
    response = _start(client, user, {"skoleleder": "x"})
    assert response.status_code == 422
    body = response.json()
    assert set(body["extraErrors"]) == {
        "skoleleder", "frist_skoleleder", "puf_gruppe", "frist_puf", "dokumenter"
    }  # fmt: skip
    assert session.exec(select(ProcessRun)).all() == []
    assert mock_spiff_app._state["instances"] == {}


def test_start_sends_start_data_url_and_service_account(client, user, session, sprog, monkeypatch):
    monkeypatch.setattr(settings, "WORKFLOW_APP_URL", "https://workflow.test/")
    monkeypatch.setattr(settings, "SPIFF_SERVICE_ACCOUNT", "svc_pov")
    response = _start(client, user, {**VALID, "ekstra": "fjernes"})
    assert response.status_code == 201, response.text
    data = _instance(session, response.json()["id"])["data"]
    assert data["start"] == VALID  # kun skemaets felter
    assert data["workflow_url"] == "https://workflow.test"
    assert data["servicekonto"] == "svc_pov"
    assert data["case_id"] == CASE


def test_school_leader_and_puf_group_are_assigned_to_their_steps(client, user, session, sprog):
    run_id = _start(client, user, VALID).json()["id"]
    sl_step = session.exec(
        select(ProcessStep).where(ProcessStep.name == "Skoleleders godkendelse")
    ).one()
    rows = session.exec(
        select(ProcessRunParticipant).where(ProcessRunParticipant.run_id == run_id)
    ).all()
    puf_step = session.exec(select(ProcessStep).where(ProcessStep.name == "PUF-godkendelse")).one()
    assert {(r.principal_type, r.principal, r.step_id, r.access) for r in rows} == {
        (PrincipalType.USER, SL, sl_step.id, ParticipantAccess.ACT),
        (PrincipalType.GROUP, PUF_GROUP, puf_step.id, ParticipantAccess.ACT),
    }


@pytest.mark.parametrize("group", ["9002", "", None])
def test_changed_or_missing_group_is_rejected(client, user, session, sprog, group):
    form = {k: v for k, v in VALID.items() if k != "puf_gruppe"}
    if group is not None:
        form["puf_gruppe"] = group
    response = _start(client, user, form)
    assert response.status_code == 422
    assert "puf_gruppe" in response.json()["extraErrors"]
    assert session.exec(select(ProcessRun)).all() == []


@pytest.mark.parametrize("has_form", [True, False])
def test_start_is_refused_when_the_model_lacks_the_group(
    client, user, session, sprog, monkeypatch, has_form
):
    """Uden gruppe ville alle, der ser kørslen, kunne løse PUF-steppet."""
    form = {"form_schema": {"type": "object", "title": "T", "properties": {}}, "form_ui_schema": {}}
    monkeypatch.setattr(SpiffClient, "start_form", lambda self, m: form if has_form else None)
    response = _start(client, user, {})
    assert response.status_code == 422
    assert "PUF-godkendelse" in response.json()["extraErrors"]["__errors"][0]
    assert session.exec(select(ProcessRun)).all() == []


def test_only_the_puf_group_may_act_on_the_puf_step(client, user, sprog):
    from app.core.action_ref import ActionKind, ActionRef, sign_action_ref

    run_id = _start(client, user, VALID).json()["id"]
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "godkendt"})
    for az in (AF, SL, OTHER):
        step = _run(client, user, az, run_id)["steps"][1]
        assert step["action_element"]["actions"] == []
        assert step["action_element"]["description"] == "Opgaven er tildelt en anden."
        for kind in (ActionKind.OPEN_TASK, ActionKind.SUBMIT_TASK):
            ref = sign_action_ref(ActionRef(run_id, step["id"], kind, az, "x"))
            assert client.post(EXECUTE, json={"ref": ref}, headers=user(az)).status_code == 409
    step = _run(client, user, PUF, run_id)["steps"][1]
    ref = step["action_element"]["actions"][0]["ref"]
    assert client.post(EXECUTE, json={"ref": ref}, headers=user(AF)).status_code == 400
    assert client.post(EXECUTE, json={"ref": ref}, headers=user(PUF)).status_code == 200


def test_only_the_chosen_school_leader_gets_the_sl_action(client, user, sprog):
    run_id = _start(client, user, VALID).json()["id"]
    sl_step = _run(client, user, SL, run_id)["steps"][0]
    assert sl_step["action_element"]["actions"][0]["label"] == "Åbn opgave"
    other_step = _run(client, user, OTHER, run_id)["steps"][0]
    assert other_step["action_element"]["actions"] == []
    assert other_step["action_element"]["description"] == "Opgaven er tildelt en anden."


def test_other_user_cannot_use_a_school_leaders_ref(client, user, sprog):
    """En ref er bundet til brugeren; en anden bruger kan heller ikke åbne steppet med sin egen."""
    run_id = _start(client, user, VALID).json()["id"]
    from app.core.action_ref import ActionKind, ActionRef, sign_action_ref

    step = _run(client, user, SL, run_id)["steps"][0]
    task_guid = "x"
    ref = sign_action_ref(ActionRef(run_id, step["id"], ActionKind.OPEN_TASK, OTHER, task_guid))
    response = client.post(EXECUTE, json={"ref": ref}, headers=user(OTHER))
    assert response.status_code == 409
    assert "tildelt en anden" in response.json()["detail"]


def test_assigned_user_without_case_access_cannot_start(client, user, session, sprog):
    """En deltager ser sin kørsel, men hverken sagen eller startformularen, og intet oprettes."""
    outsider = "az70005"
    run_id = _start(client, user, {**VALID, "skoleleder": outsider}).json()["id"]
    assert client.put(f"/api/v2/cases/sbsys/{CASE}", headers=user(outsider)).status_code == 404
    assert client.get("/api/v2/cases", headers=user(outsider)).json()["items"] == []
    assert _run(client, user, outsider, run_id)["id"] == run_id
    assert client.get(START_FORM, headers=user(outsider)).status_code == 404
    instances = len(mock_spiff_app._state["instances"])
    body = {"workflow": "sprog-plus", "formData": VALID}
    assert client.post(RUNS, json=body, headers=user(outsider)).status_code == 404
    assert [r.id for r in session.exec(select(ProcessRun)).all()] == [run_id]
    assert len(mock_spiff_app._state["instances"]) == instances


# --- Forløb ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sl,puf,expected",
    [
        ("godkendt", "godkendt", ["completed", "completed"]),
        ("afvist", None, ["completed", "skipped"]),
        ("godkendt", "afvist", ["completed", "completed"]),
    ],
)
def test_sprog_plus_flows(client, user, session, sprog, sl, puf, expected):
    run_id = _start(client, user, VALID).json()["id"]
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": sl})
    if puf:
        form = {"beslutning_puf": puf}
        if puf == "godkendt":
            form["f2_sagsnummer"] = "F2-1"
        _act(client, user, PUF, run_id, 1, form)
    run = _run(client, user, AF, run_id)
    assert [s["status"] for s in run["steps"]] == expected
    assert run["status"] == "completed"
    assert _instance(session, run_id)["status"] == "complete"


def test_puf_approval_requires_f2_case_number(client, user, sprog):
    run_id = _start(client, user, VALID).json()["id"]
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "godkendt"})
    step = _run(client, user, PUF, run_id)["steps"][1]
    view = client.post(
        EXECUTE, json={"ref": step["action_element"]["actions"][0]["ref"]}, headers=user(PUF)
    ).json()["view"]
    response = client.post(
        EXECUTE,
        json={"ref": view["actions"][0]["ref"], "formData": {"beslutning_puf": "godkendt"}},
        headers=user(PUF),
    ).json()
    assert response["type"] == "view"
    assert "f2_sagsnummer" in response["view"]["extraErrors"]
