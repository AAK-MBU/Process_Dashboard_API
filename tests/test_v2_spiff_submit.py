"""Afsendelse af tasks: validering i API'et, skema fra serveren, Spiffs udfald og mock-Spiff."""

import logging

import mock_spiff.app as mock_spiff_app
import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.integrations.spiff import SpiffClient, SpiffError, SpiffValidationError
from app.models import ProcessRun, ProcessStepRun, StepRunStatus, WorkflowType
from app.services import actions as actions_module
from app.services import form_cache
from tests.seed_helpers import seed_v2_demo

EXECUTE = "/api/v2/actions/execute"
VALID = {"anmodningstype": "Skoleskift", "begrundelse": "Familien flytter."}


@pytest.fixture()
def started(client, user, session, spiff):
    form_cache.clear()
    seed_v2_demo.seed(session)
    client.put("/api/v2/cases/sbsys/261901", headers=user("az90001"))
    response = client.post(
        "/api/v2/cases/sbsys/261901/runs",
        json={"workflow": "godkendelsesflow"},
        headers=user("az90001"),
    )
    assert response.status_code == 201
    return response.json()


def _open(client, user, run) -> dict:
    ref = run["steps"][0]["action_element"]["actions"][0]["ref"]
    response = client.post(EXECUTE, json={"ref": ref}, headers=user("az90001"))
    assert response.status_code == 200, response.text
    return response.json()["view"]


def _submit(client, user, view, form):
    ref = view["actions"][0]["ref"]
    return client.post(EXECUTE, json={"ref": ref, "formData": form}, headers=user("az90001"))


def _instance(session, run) -> dict:
    stored = session.get(ProcessRun, run["id"])
    session.refresh(stored)
    return mock_spiff_app._state["instances"][stored.spiff_instance_id]


def _step(session, run, index=0) -> ProcessStepRun:
    step = session.get(ProcessStepRun, run["steps"][index]["id"])
    session.refresh(step)
    return step


def test_start_sends_case_data_via_start_message(session, started):
    data = _instance(session, started)["data"]
    assert data["case_number"] == "SBSYS-26-A901"
    assert data["enhed"] == "Skole A"
    assert data["run_id"] == started["id"]


def test_invalid_data_is_rejected_by_the_api_without_put(
    client, user, session, started, monkeypatch
):
    calls = []
    original = SpiffClient.put_task
    monkeypatch.setattr(
        SpiffClient, "put_task", lambda self, *a: calls.append(a) or original(self, *a)
    )
    view = _open(client, user, started)
    response = _submit(client, user, view, {"anmodningstype": "Ukendt", "foraeldre_samtykke": "ja"})
    body = response.json()
    assert body["type"] == "view"
    assert set(body["view"]["extraErrors"]) == {
        "anmodningstype",
        "begrundelse",
        "foraeldre_samtykke",
    }
    assert calls == []
    assert _instance(session, started)["position"] == 0
    assert _step(session, started).status == StepRunStatus.ACTION_REQUIRED


def test_schema_is_refetched_from_spiff_when_not_cached(client, user, session, started):
    view = _open(client, user, started)
    form_cache.clear()
    response = _submit(client, user, view, {"anmodningstype": "Skoleskift"})
    assert response.json()["view"]["extraErrors"] == {
        "begrundelse": {"__errors": ["Feltet skal udfyldes."]}
    }
    assert _submit(client, user, view, VALID).json()["type"] == "close"


def test_validation_uses_the_cached_spiff_schema(client, user, session, started, monkeypatch):
    """Skemaet ved afsendelse er det, Spiff gav ved åbning; Spiff spørges ikke igen."""
    view = _open(client, user, started)
    monkeypatch.setattr(
        SpiffClient, "get_task", lambda *a: (_ for _ in ()).throw(AssertionError("refetched"))
    )
    response = _submit(client, user, view, {"anmodningstype": "Skoleskift"})
    assert "begrundelse" in response.json()["view"]["extraErrors"]


def test_spiff_rejection_after_api_accepts_shows_root_error(
    client, user, session, started, monkeypatch, caplog
):
    monkeypatch.setenv("SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA", "true")
    monkeypatch.setattr(actions_module, "validate_form", lambda *a, **k: {})
    view = _open(client, user, started)
    with caplog.at_level(logging.WARNING, logger="app.services.actions"):
        response = _submit(client, user, view, {"anmodningstype": "Skoleskift"})
    body = response.json()
    assert body["type"] == "view"
    assert body["view"]["extraErrors"] == {
        "__errors": ["Task data validation failed: 'begrundelse' is a required property"]
    }
    assert any("Validators disagree" in r.message for r in caplog.records)
    assert _step(session, started).status == StepRunStatus.ACTION_REQUIRED


def test_instance_error_marks_step_failed(client, user, session, started, spiff):
    view = _open(client, user, started)
    instance_id = session.get(ProcessRun, started["id"]).spiff_instance_id
    spiff._http.post(f"http://mock-spiff/mock/process-instances/{instance_id}/fail-next-submit")
    response = _submit(client, user, view, VALID)
    assert response.json() == {
        "type": "close",
        "message": "Opgaven blev sendt, men workflowet fejlede: "
        "Error evaluating script task 'send_brev': SBSYS svarede ikke",
    }
    # Scripttasken uden step fejlede i Spiff; fejlen vises på det sendte step.
    step = _step(session, started)
    assert step.status == StepRunStatus.FAILED
    assert step.failure["error"] == "spiff_task_error"
    assert step.failure["task_spec"] == "Task_send_brev"
    run = client.get(f"/api/v2/runs/{started['id']}", headers=user("az90001")).json()
    assert run["status"] == "failed"
    element = run["steps"][0]["action_element"]
    assert element["error"]["type"] == "step_failed"
    assert "SBSYS svarede ikke" in element["error"]["description"]
    assert element["actions"] == []


def test_valid_submit_reconciles_the_next_step(client, user, session, started):
    view = _open(client, user, started)
    assert _submit(client, user, view, VALID).json() == {
        "type": "close",
        "message": "Opgaven er sendt.",
    }
    assert _step(session, started, 0).status == StepRunStatus.SUCCESS
    assert _step(session, started, 1).status == StepRunStatus.ACTION_REQUIRED


# --- Spiff-klienten og mock-Spiff ---------------------------------------------------


@pytest.fixture()
def mock_client():
    mock_spiff_app.reset()
    return TestClient(mock_spiff_app.app)


def test_mock_does_not_validate_on_put_by_default(mock_client):
    client = SpiffClient("http://mock", http=mock_client)
    instance = client.start_instance(
        "procesoverblik/sprog-plus", {}, "procesoverblik/start-sprog-plus"
    )
    task = client.list_ready_tasks("procesoverblik/sprog-plus", instance)[0]
    client.put_task(instance, task.guid, {"henvisningsaarsag": 42})  # accepteret som i Spiff
    assert (
        client.list_ready_tasks("procesoverblik/sprog-plus", instance)[0].task_spec
        == "task_sprogvurdering"
    )


def test_mock_emulates_spiff_server_validation(mock_client, monkeypatch):
    monkeypatch.setenv("SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA", "true")
    client = SpiffClient("http://mock", http=mock_client)
    instance = client.start_instance(
        "procesoverblik/sprog-plus", {}, "procesoverblik/start-sprog-plus"
    )
    task = client.list_ready_tasks("procesoverblik/sprog-plus", instance)[0]
    with pytest.raises(SpiffValidationError) as error:
        client.put_task(instance, task.guid, {"henvisningsaarsag": "Ukendt"})
    assert error.value.message.startswith("Task data validation failed: ")
    assert error.value.message.endswith("at path: henvisningsaarsag")


def test_create_and_run_fallback_without_message(mock_client):
    client = SpiffClient("http://mock", http=mock_client)
    instance = client.start_instance("procesoverblik/godkendelsesflow", {"x": 1})
    assert (
        client.instance_status("procesoverblik/godkendelsesflow", instance) == "user_input_required"
    )
    assert mock_spiff_app._state["instances"][instance]["data"] == {}  # body ignoreres


def test_unknown_start_message_is_an_error(mock_client):
    client = SpiffClient("http://mock", http=mock_client)
    with pytest.raises(SpiffError):
        client.start_instance("procesoverblik/godkendelsesflow", {}, "procesoverblik/ukendt")


def test_api_key_authentication(mock_client, monkeypatch):
    monkeypatch.setenv("MOCK_SPIFF_API_KEY", "service-key")
    model, message = "procesoverblik/godkendelsesflow", "procesoverblik/start-godkendelsesflow"
    with pytest.raises(SpiffError):
        SpiffClient("http://mock", http=mock_client).start_instance(model, {}, message)
    with pytest.raises(SpiffError):
        SpiffClient("http://mock", api_key="wrong", http=mock_client).start_instance(
            model, {}, message
        )
    good = SpiffClient("http://mock", api_key="service-key", http=mock_client)
    assert good._auth_headers() == {"SpiffWorkflow-Api-Key": "service-key"}
    assert good.start_instance(model, {}, message)
    bearer = SpiffClient("http://mock", token="t", api_key="service-key", http=mock_client)
    assert bearer._auth_headers() == {"Authorization": "Bearer t"}


def test_seed_workflow_types_have_start_messages(session, client):
    seed_v2_demo.seed(session)
    names = {w.key: w.spiff_message_name for w in session.exec(select(WorkflowType)).all()}
    assert names == {
        "godkendelsesflow": "procesoverblik/start-godkendelsesflow",
        "sprog-plus": "procesoverblik/start-sprog-plus",
    }


def test_reseed_backfills_missing_start_messages(session, client):
    seed_v2_demo.seed(session)
    for workflow in session.exec(select(WorkflowType)).all():
        workflow.spiff_message_name = None
        session.add(workflow)
    session.commit()
    assert seed_v2_demo.seed(session) == []
    assert all(w.spiff_message_name for w in session.exec(select(WorkflowType)).all())
