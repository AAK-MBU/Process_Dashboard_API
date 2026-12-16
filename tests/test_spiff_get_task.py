"""En opgave, som ``GET /v1.0/tasks/{instans}/{guid}`` i spiffworkflow-backend svarer med den."""

import httpx

from app.integrations.spiff import SpiffClient


def test_get_task_reads_spiffs_task_show_response():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}

    def handler(request: httpx.Request) -> httpx.Response:
        with_form = request.url.params.get("with_form_data") == "true"
        return httpx.Response(
            200,
            json={
                "guid": "g-1",
                "process_instance_id": 93,
                "properties_json": {"task_spec": "Task_godkend"},
                "name_for_display": "Godkendelse",
                "typename": "UserTask",
                "state": "READY",
                "form_schema": schema if with_form else None,
                "form_ui_schema": {} if with_form else None,
                "data": {"a": "x"} if with_form else None,
            },
        )

    client = SpiffClient("http://spiff", http=httpx.Client(transport=httpx.MockTransport(handler)))
    task = client.get_task("93", "g-1")

    assert (task.guid, task.task_spec, task.title) == ("g-1", "Task_godkend", "Godkendelse")
    assert task.form_schema == schema
    assert task.data == {"a": "x"}
    assert task.is_ready_human_task
