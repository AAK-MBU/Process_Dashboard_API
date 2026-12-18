"""Handlinger på steps og /actions/execute (kontraktens afsnit 6)."""

import pytest
from sqlmodel import select

from app.adapters.base import BaseRerunAdapter, RerunResult
from app.adapters.registry import RerunAdapterRegistry
from app.core.action_ref import ActionKind, ActionRef, sign_action_ref
from app.integrations.spiff import SpiffClient, get_spiff_client
from app.main import app
from app.models import ProcessRun, ProcessStepRun, StepRunStatus
from app.services.actions import error_schema, filter_form_data
from tests.seed_helpers import seed_v2_demo

EXECUTE = "/api/v2/actions/execute"


@pytest.fixture()
def started(client, user, session, spiff):
    """En nystartet Godkendelsesflow-kørsel på sag A901 (Skole A)."""
    seed_v2_demo.seed(session)
    client.put("/api/v2/cases/sbsys/261901", headers=user("az90001"))
    response = client.post(
        "/api/v2/cases/sbsys/261901/runs",
        json={"workflow": "godkendelsesflow"},
        headers=user("az90001"),
    )
    assert response.status_code == 201
    return response.json()


def _action(run: dict, index: int) -> dict:
    return run["steps"][index]["action_element"]["actions"][0]


def test_open_task_returns_view(client, user, started):
    response = client.post(
        EXECUTE, json={"ref": _action(started, 0)["ref"], "formData": {}}, headers=user("az90001")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["type"] == "view"
    view = body["view"]
    assert view["title"] == "Beskriv anmodningen"
    assert view["subtitle"] == "Godkendelsesflow · SBSYS-26-A901"
    assert view["schema"]["required"] == ["anmodningstype", "begrundelse"]
    assert view["uiSchema"]["begrundelse"]["ui:widget"] == "textarea"
    # Task-data indeholder sagsdata fra start; kun formularens felter sendes med.
    assert view["formData"] == {}
    assert view["actions"] == [
        {"ref": view["actions"][0]["ref"], "label": "Send", "style": "primary", "expects": "close"}
    ]


def test_submit_invalid_returns_view_with_errors(client, user, session, started):
    view = client.post(
        EXECUTE, json={"ref": _action(started, 0)["ref"], "formData": {}}, headers=user("az90001")
    ).json()["view"]
    form = {"anmodningstype": "Skoleskift", "begrundelse": "", "oensket_startdato": "1/2"}
    response = client.post(
        EXECUTE, json={"ref": view["actions"][0]["ref"], "formData": form}, headers=user("az90001")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["type"] == "view"
    assert body["view"]["formData"] == form
    assert body["view"]["extraErrors"] == {
        "begrundelse": {"__errors": ["Feltet skal udfyldes."]},
        "oensket_startdato": {"__errors": ["Skal være en dato (ÅÅÅÅ-MM-DD)."]},
    }
    step = session.get(ProcessStepRun, started["steps"][0]["id"])
    session.refresh(step)
    assert step.status == StepRunStatus.ACTION_REQUIRED


def test_submit_valid_closes_and_advances_steps(client, user, session, started):
    view = client.post(
        EXECUTE, json={"ref": _action(started, 0)["ref"], "formData": {}}, headers=user("az90001")
    ).json()["view"]
    form = {"anmodningstype": "Skoleskift", "begrundelse": "Familien flytter til Viby."}
    response = client.post(
        EXECUTE, json={"ref": view["actions"][0]["ref"], "formData": form}, headers=user("az90001")
    )
    assert response.json() == {"type": "close", "message": "Opgaven er sendt."}
    run = client.get(f"/api/v2/runs/{started['id']}", headers=user("az90001")).json()
    assert [s["status"] for s in run["steps"]] == [
        "completed",
        "action_required",
        "pending",
        "pending",
        "pending",
    ]
    assert run["steps"][1]["action_element"]["title"] == "Godkendt af skoleleder"
    # Næste task viser kun sine egne felter, ikke data fra den forrige.
    next_view = client.post(
        EXECUTE, json={"ref": _action(run, 1)["ref"], "formData": {}}, headers=user("az90001")
    ).json()["view"]
    assert next_view["formData"] == {}
    assert set(next_view["schema"]["properties"]) == {"beslutning", "bemaerkning"}
    # Den gamle submit-ref virker ikke igen (steppet venter ikke længere).
    again = client.post(
        EXECUTE, json={"ref": view["actions"][0]["ref"], "formData": form}, headers=user("az90001")
    )
    assert again.status_code == 409
    step = session.get(ProcessStepRun, started["steps"][0]["id"])
    session.refresh(step)
    assert step.last_modified_by == "az90001"


def test_whole_flow_completes_the_human_steps(client, user, started):
    answers = [
        {"anmodningstype": "Udvidet SFO-tid", "begrundelse": "Arbejdstider."},
        {"beslutning": "Godkendt"},
        {"beslutning": "Godkendt", "svarfrist": "2026-12-01"},
    ]
    # Refs er bundet til brugeren, så kørslen hentes som AF-medarbejderen.
    run = client.get(f"/api/v2/runs/{started['id']}", headers=user("az90011")).json()
    for index, form in enumerate(answers):
        view = client.post(
            EXECUTE, json={"ref": _action(run, index)["ref"]}, headers=user("az90011")
        ).json()["view"]
        closed = client.post(
            EXECUTE,
            json={"ref": view["actions"][0]["ref"], "formData": form},
            headers=user("az90011"),
        )
        assert closed.json()["type"] == "close"
        run = client.get(f"/api/v2/runs/{run['id']}", headers=user("az90011")).json()
    assert [s["status"] for s in run["steps"]] == [
        "completed", "completed", "completed", "pending", "pending",
    ]  # fmt: skip
    assert run["current_step"]["name"] == "Afgørelse sendt"


def test_ref_errors(client, user, started):
    ref = _action(started, 0)["ref"]
    assert client.post(EXECUTE, json={"ref": "garbage"}, headers=user("az90001")).status_code == 400
    # Udstedt til en anden bruger (az90011 kan godt se kørslen)
    assert client.post(EXECUTE, json={"ref": ref}, headers=user("az90011")).status_code == 400
    tampered = ref[:-3] + ("AAA" if not ref.endswith("AAA") else "BBB")
    assert client.post(EXECUTE, json={"ref": tampered}, headers=user("az90001")).status_code == 400
    expired = sign_action_ref(
        ActionRef(started["id"], started["steps"][0]["id"], ActionKind.OPEN_TASK, "az90001", "g"),
        ttl_seconds=-10,
    )
    assert client.post(EXECUTE, json={"ref": expired}, headers=user("az90001")).status_code == 400


def test_invisible_run_is_404(client, user, started):
    ref = sign_action_ref(
        ActionRef(started["id"], started["steps"][0]["id"], ActionKind.OPEN_TASK, "az90002", "g")
    )
    assert client.post(EXECUTE, json={"ref": ref}, headers=user("az90002")).status_code == 404


def test_spiff_unavailable(client, user, started):
    """Lister kalder ikke Spiff; knappen vises ud fra databasen, og åbning giver 502."""
    app.dependency_overrides[get_spiff_client] = lambda: SpiffClient("http://127.0.0.1:9")
    run = client.get(f"/api/v2/runs/{started['id']}", headers=user("az90001")).json()
    element = run["steps"][0]["action_element"]
    assert element["actions"][0]["label"] == "Åbn opgave"
    response = client.post(
        EXECUTE, json={"ref": _action(started, 0)["ref"]}, headers=user("az90001")
    )
    assert response.status_code == 502


# --- Genstart -----------------------------------------------------------------------


class FakeAdapter(BaseRerunAdapter):
    def __init__(self):
        self.calls = []

    async def can_rerun(self, process_run_id: int) -> bool:
        return True

    async def trigger_rerun(self, process_run_id: int, **kwargs):
        self.calls.append((process_run_id, kwargs))
        return RerunResult.SUCCESS, "queued"

    def get_adapter_name(self) -> str:
        return "fake"


@pytest.fixture()
def fake_adapter(monkeypatch):
    adapter = FakeAdapter()
    monkeypatch.setattr(RerunAdapterRegistry, "_instance", adapter)
    return adapter


def _failed_run(session, case_id: str) -> ProcessRun:
    return session.exec(select(ProcessRun).where(ProcessRun.case_id == case_id)).one()


def test_failed_step_offers_rerun_and_rerun_closes(client, user, session, fake_adapter, spiff):
    seed_v2_demo.seed(session)
    run = _failed_run(session, "261102")  # Skole A, Godkendelse nr. 2: "Afgørelse sendt" fejlet
    body = client.get(f"/api/v2/runs/{run.id}", headers=user("az90001")).json()
    failed = body["steps"][3]
    assert failed["status"] == "failed"
    element = failed["action_element"]
    assert element["error"] == {"type": "step_failed", "description": "Demo: SBSYS svarede ikke"}
    action = element["actions"][0]
    assert (action["label"], action["style"], action["expects"]) == (
        "Genstart step",
        "secondary",
        "close",
    )
    response = client.post(EXECUTE, json={"ref": action["ref"]}, headers=user("az90001"))
    assert response.status_code == 200, response.text
    assert response.json() == {"type": "close", "message": "Steppet er sat til genstart."}
    assert fake_adapter.calls and fake_adapter.calls[0][1]["workitem_id"] == 9000 + run.id
    after = client.get(f"/api/v2/runs/{run.id}", headers=user("az90001")).json()
    assert after["steps"][3]["status"] == "pending"
    assert after["steps"][3]["action_element"] is None
    # En brugt genstart-ref afvises, fordi steppet ikke længere er fejlet.
    assert (
        client.post(EXECUTE, json={"ref": action["ref"]}, headers=user("az90001")).status_code
        == 409
    )


def test_step_run_rerun_endpoint(client, user, session, fake_adapter):
    seed_v2_demo.seed(session)
    run = _failed_run(session, "261102")
    step_id = next(s.id for s in run.steps if s.status == StepRunStatus.FAILED)
    hidden = client.post(f"/api/v2/step-runs/{step_id}/rerun", headers=user("az90002"))
    assert hidden.status_code == 404
    response = client.post(f"/api/v2/step-runs/{step_id}/rerun", headers=user("az90001"))
    assert response.status_code == 200, response.text
    assert response.json()["rerun_result"]["result"] == "success"
    assert response.json()["step_run"]["status"] == "pending"
    again = client.post(f"/api/v2/step-runs/{step_id}/rerun", headers=user("az90001"))
    assert again.status_code == 400


def test_helpers():
    schema = {"properties": {"a": {}, "b": {}}}
    assert filter_form_data(schema, {"a": 1, "case_id": "x"}) == {"a": 1}
    assert filter_form_data({}, {"a": 1}) == {}
    assert error_schema({"a": ["x"], "adresse.postnr": ["y"], "": ["z"]}) == {
        "a": {"__errors": ["x"]},
        "adresse": {"postnr": {"__errors": ["y"]}},
        "__errors": ["z"],
    }
