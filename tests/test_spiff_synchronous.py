"""Spiff skal køre synkront, og årsagen til et 502 skal stå i loggen."""

import logging

import httpx
import pytest

from app.integrations.spiff import SpiffClient, SpiffError, get_spiff_client
from app.main import app


def _recording_client(calls: list[httpx.Request]) -> SpiffClient:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"id": 93, "process_instance": {"id": 93}})

    return SpiffClient("http://spiff", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_calls_that_advance_an_instance_are_synchronous():
    calls: list[httpx.Request] = []
    client = _recording_client(calls)
    client.start_instance("g/m", {"a": 1}, message_name="besked")
    client.start_instance("g/m", {})  # create + run
    client.put_task("93", "guid", {"b": 2})

    modes = {(r.method, r.url.path): r.url.params.get("execution_mode") for r in calls}
    assert modes[("POST", "/v1.0/messages/besked")] == "synchronous"
    assert modes[("POST", "/v1.0/process-instances/g:m/93/run")] == "synchronous"
    assert modes[("PUT", "/v1.0/tasks/93/guid")] == "synchronous"


def _broken_client() -> SpiffClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("CERTIFICATE_VERIFY_FAILED", request=request)

    return SpiffClient("http://spiff", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_connection_error_names_the_cause():
    with pytest.raises(SpiffError, match="ConnectError: CERTIFICATE_VERIFY_FAILED"):
        _broken_client().put_task("1", "g", {})


def test_502_logs_the_cause_but_does_not_return_it(client, user, session, caplog):
    from app.models import MockCaseSystemCase, Process, WorkflowType

    process = Process(name="P")
    session.add(process)
    session.commit()
    session.add(
        WorkflowType(
            key="wf",
            label="W",
            case_system="sbsys",
            process_id=process.id,
            spiff_model="g/m",
            spiff_message_name="besked-uden-forbindelse",
        )
    )
    session.add(
        MockCaseSystemCase(
            case_system="sbsys", case_id="9001", case_number="N-9001", access=["az1"]
        )
    )
    session.commit()
    assert client.put("/api/v2/cases/sbsys/9001", headers=user("az1")).status_code == 200

    app.dependency_overrides[get_spiff_client] = _broken_client
    try:
        with caplog.at_level(logging.WARNING):
            response = client.get(
                "/api/v2/cases/sbsys/9001/workflows/wf/start-form", headers=user("az1")
            )
    finally:
        app.dependency_overrides.pop(get_spiff_client, None)
    assert response.status_code == 502
    assert response.json()["detail"] == "Spiff is unavailable"
    assert "CERTIFICATE_VERIFY_FAILED" in caplog.text
