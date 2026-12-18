"""Mock af Spiff Arenas REST API: præcis de kald, ``app.integrations.spiff.SpiffClient`` laver.

Modellerne og formularerne står i ``forms.py``. Hver instans gennemløber modellens
tasks i rækkefølge; den første ufuldførte task er READY. ``task-info`` viser de nåede
tasks (COMPLETED/READY); tasks efter en tidlig afslutning vises ikke, som i Spiff. Tilstanden ligger i hukommelsen
og gemmes i ``MOCK_SPIFF_STATE_FILE``, hvis den er sat.

Opfører sig som spiffworkflow-backend:

- ``POST /v1.0/messages/{besked}`` starter modellen med body'en som data og svarer
  ``200 {"task_data", "process_instance"}``. ``create``/``run`` ignorerer body'en.
- ``GET /v1.0/public/messages/form/{besked}`` svarer med startformularen på beskedens
  message start event (``{"form": {...}}``; tom ``form`` uden formular, 400 for en
  ukendt besked).
- En task med ``end_unless`` afslutter instansen, hvis beslutningen ikke er den forventede.
- ``PUT /v1.0/tasks/...`` validerer IKKE data, medmindre
  ``SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA=true``; så svares 400
  med ``task_data_validation_error`` og én engelsk tekst (første fejl), som Spiff gør.
- Er ``MOCK_SPIFF_API_KEY`` sat, kræves ``SpiffWorkflow-Api-Key`` med den værdi eller en
  ``Authorization: Bearer``-header.
- Testkrog: ``POST /mock/process-instances/{id}/fail-next-submit`` får næste afsendelse
  til at fejle instansen (status ``error``), som når en scripttask fejler i Spiff: den
  sendte task er COMPLETED, og scripttasken ``Task_send_brev`` står i ``task-info`` som
  ERROR.
- Testkrog: ``POST /mock/process-instances/{id}/terminate`` afslutter instansen som
  terminering (status ``terminated``, den klare task CANCELLED).

    uvicorn app:app --port 8080        # fra scripts/mock_spiff
"""

import json
import os
import re
import threading
import uuid
from datetime import date
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

try:  # som pakke (tests) eller som script (Docker)
    from .forms import MESSAGES, MODELS, START_FORMS
except ImportError:  # pragma: no cover
    from forms import MESSAGES, MODELS, START_FORMS

app = FastAPI(title="Mock Spiff Arena")

_STATE_FILE = os.environ.get("MOCK_SPIFF_STATE_FILE")
_lock = threading.Lock()
_state: dict[str, Any] = {"next_id": 1, "instances": {}}


def _load() -> None:
    if _STATE_FILE and os.path.exists(_STATE_FILE):
        with open(_STATE_FILE, encoding="utf-8") as f:
            _state.update(json.load(f))


def _save() -> None:
    if _STATE_FILE:
        tmp = _STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False)
        os.replace(tmp, _STATE_FILE)


_load()


def reset() -> None:
    """Tøm tilstanden (bruges af tests)."""
    with _lock:
        _state["next_id"] = 1
        _state["instances"] = {}


def _validate_enabled() -> bool:
    flag = os.environ.get("SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA", "")
    return flag.lower() in ("1", "true", "yes")


@app.middleware("http")
async def _auth(request: Request, call_next):
    expected = os.environ.get("MOCK_SPIFF_API_KEY")
    if expected and request.url.path.startswith("/v1.0/"):
        api_key = request.headers.get("SpiffWorkflow-Api-Key")
        bearer = request.headers.get("Authorization", "").startswith("Bearer ")
        if not bearer and api_key != expected:
            return JSONResponse(
                status_code=401,
                content={"error_code": "not_authenticated", "message": "No valid credentials"},
            )
    return await call_next(request)


def _new_instance(model: str, data: dict) -> str:
    instance_id = str(_state["next_id"])
    _state["next_id"] += 1
    _state["instances"][instance_id] = {
        "model": model,
        "position": 0,
        "data": dict(data),
        "status": "not_started",
        "fail_next": False,
        "reached": 0,
        "error_task": False,
    }
    return instance_id


def _instance_json(instance_id: str, inst: dict) -> dict:
    return {
        "id": int(instance_id),
        "process_model_identifier": inst["model"],
        "status": inst["status"],
    }


def _model(modified: str) -> tuple[str, list[dict]]:
    model = modified.replace(":", "/")
    if model not in MODELS:
        raise HTTPException(404, {"error_code": "process_model_not_found", "message": model})
    return model, MODELS[model]


def _instance(instance_id: str) -> dict:
    inst = _state["instances"].get(str(instance_id))
    if inst is None:
        raise HTTPException(404, {"error_code": "process_instance_not_found"})
    return inst


def _guid(instance_id: str, task_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"mock-spiff/{instance_id}/{task_id}"))


def _task_state(inst: dict, index: int) -> str:
    position = inst["position"]
    if index < position:
        return "COMPLETED"
    if index == position:
        return "CANCELLED" if inst["status"] == "terminated" else "READY"
    return "FUTURE"


def _reached(inst: dict) -> int:
    """Antal tasks, instansen er nået til (inkl. den klare)."""
    count = inst.get("reached", inst["position"])
    if inst["status"] in ("user_input_required", "terminated"):
        count = max(count, inst["position"] + 1)
    return min(count, len(MODELS[inst["model"]]))


def _task_info_json(instance_id: str, inst: dict, index: int) -> dict:
    """En task, som ``task-info`` viser den."""
    spec = MODELS[inst["model"]][index]
    return {
        "guid": _guid(instance_id, spec["id"]),
        "bpmn_identifier": spec["id"],
        "bpmn_name": spec["title"],
        "typename": "UserTask",
        "state": _task_state(inst, index),
    }


def _task_show_json(instance_id: str, inst: dict, index: int, with_form_data: bool) -> dict:
    """En task, som ``GET /v1.0/tasks/...`` viser den: intet ``bpmn_identifier``, og
    formular og data er kun udfyldt med ``with_form_data``."""
    spec = MODELS[inst["model"]][index]
    return {
        "guid": _guid(instance_id, spec["id"]),
        "process_instance_id": int(instance_id),
        "properties_json": {"task_spec": spec["id"]},
        "name_for_display": spec["title"],
        "typename": "UserTask",
        "state": _task_state(inst, index),
        "form_schema": spec["schema"] if with_form_data else None,
        "form_ui_schema": spec["ui_schema"] if with_form_data else None,
        "data": inst["data"] if with_form_data else None,
    }


def _next_task_json(instance_id: str, inst: dict, index: int) -> dict:
    """Næste task, som ``PUT /v1.0/tasks/...`` viser den."""
    spec = MODELS[inst["model"]][index]
    return {
        "id": _guid(instance_id, spec["id"]),
        "name": spec["id"],
        "title": spec["title"],
        "type": "UserTask",
        "state": _task_state(inst, index),
        "process_instance_id": int(instance_id),
    }


def _find_task(instance_id: str, task_guid: str) -> tuple[dict, int]:
    inst = _instance(instance_id)
    for index, spec in enumerate(MODELS[inst["model"]]):
        if _guid(instance_id, spec["id"]) == task_guid:
            return inst, index
    raise HTTPException(404, {"error_code": "task_not_found"})


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def first_error(schema: dict, data: dict) -> tuple[str, str] | None:
    """(tekst, sti) for den første fejl, som Spiffs jsonschema-validering melder den."""
    props = schema.get("properties", {})
    for field in schema.get("required", []):
        if field not in data:
            return f"'{field}' is a required property", ""
    for field, value in data.items():
        rules = props.get(field)
        if rules is None:
            continue
        kind = rules.get("type")
        types = {"string": str, "boolean": bool, "object": dict, "array": list}
        if kind in types and not isinstance(value, types[kind]):
            return f"{value!r} is not of type '{kind}'", field
        if kind == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return f"{value!r} is not of type 'integer'", field
        if "enum" in rules and value not in rules["enum"]:
            return f"{value!r} is not one of {rules['enum']!r}", field
        if rules.get("format") == "date" and isinstance(value, str):
            try:
                if not _DATE.match(value):
                    raise ValueError
                date.fromisoformat(value)
            except ValueError:
                return f"{value!r} is not a 'date'", field
    return None


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/v1.0/process-instances/{modified_model}", status_code=201)
def create_instance(modified_model: str) -> dict:
    model, _ = _model(modified_model)
    with _lock:
        instance_id = _new_instance(model, {})
        _save()
    return _instance_json(instance_id, _state["instances"][instance_id])


@app.post("/v1.0/process-instances/{modified_model}/{instance_id}/run")
def run_instance(modified_model: str, instance_id: str) -> dict:
    """Som Spiff: body'en ignoreres."""
    _model(modified_model)
    with _lock:
        inst = _instance(instance_id)
        if inst["status"] == "not_started":
            inst["status"] = "user_input_required"
        _save()
    return _instance_json(instance_id, inst)


@app.post("/v1.0/messages/{modified_message_name}")
def message_send(modified_message_name: str, body: dict = Body(default_factory=dict)):
    """Start modellen, hvis message start event har beskeden, med body'en som data."""
    message = modified_message_name.replace(":", "/")
    model = MESSAGES.get(message)
    if model is None:
        return JSONResponse(
            status_code=400,
            content={
                "error_code": "message_not_accepted",
                "message": f"No process model is waiting for message '{message}'",
            },
        )
    with _lock:
        instance_id = _new_instance(model, body)
        inst = _state["instances"][instance_id]
        inst["status"] = "user_input_required"
        _save()
    return {"task_data": inst["data"], "process_instance": _instance_json(instance_id, inst)}


@app.get("/v1.0/public/messages/form/{modified_message_name}")
def message_form_show(modified_message_name: str):
    """Startformularen på beskedens message start event (som Spiffs public_controller)."""
    message = modified_message_name.replace(":", "/")
    if message not in MESSAGES:
        return JSONResponse(
            status_code=400,
            content={
                "error_code": "message_triggerable_process_model_not_found",
                "message": f"Could not find a message triggerable process model for '{message}'",
            },
        )
    return {
        "form": START_FORMS.get(message, {}),
        "task_guid": None,
        "process_instance_id": None,
        "confirmation_message_markdown": None,
    }


@app.get("/v1.0/process-instances/{modified_model}/{instance_id}")
def instance_show(modified_model: str, instance_id: str) -> dict:
    _model(modified_model)
    inst = _instance(instance_id)
    return _instance_json(instance_id, inst)


@app.get("/v1.0/process-instances/{modified_model}/{instance_id}/task-info")
def task_info(modified_model: str, instance_id: str) -> list[dict]:
    _model(modified_model)
    inst = _instance(instance_id)
    tasks = [_task_info_json(instance_id, inst, i) for i in range(_reached(inst))]
    if inst.get("error_task"):
        tasks.append(
            {
                "guid": _guid(instance_id, "Task_send_brev"),
                "bpmn_identifier": "Task_send_brev",
                "bpmn_name": "Send brev",
                "typename": "ScriptTask",
                "state": "ERROR",
            }
        )
    return tasks


@app.get("/v1.0/tasks/{instance_id}/{task_guid}")
def get_task(instance_id: str, task_guid: str, with_form_data: bool = False) -> dict:
    inst, index = _find_task(instance_id, task_guid)
    return _task_show_json(instance_id, inst, index, with_form_data)


@app.put("/v1.0/tasks/{instance_id}/{task_guid}")
def put_task(instance_id: str, task_guid: str, data: dict = Body(default_factory=dict)):
    with _lock:
        inst, index = _find_task(instance_id, task_guid)
        if inst["status"] in ("error", "complete", "terminated") or index != inst["position"]:
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "invalid_state",
                    "message": "The task is not ready to be completed.",
                },
            )
        spec = MODELS[inst["model"]][index]
        if _validate_enabled():
            error = first_error(spec["schema"], data)
            if error:
                message = f"Task data validation failed: {error[0]}"
                if error[1]:
                    message += f" at path: {error[1]}"
                return JSONResponse(
                    status_code=400,
                    content={
                        "error_code": "task_data_validation_error",
                        "message": message,
                        "status_code": 400,
                    },
                )
        inst["data"].update(data)
        if inst.get("fail_next"):
            inst["fail_next"] = False
            inst["status"] = "error"
            inst["position"] += 1
            inst["reached"] = inst["position"]
            inst["error_task"] = True
            _save()
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "task_error",
                    "message": "Error evaluating script task 'send_brev': SBSYS svarede ikke",
                },
            )
        inst["position"] += 1
        inst["reached"] = inst["position"]
        end = spec.get("end_unless")
        if end and inst["data"].get(end["field"]) != end["equals"]:
            inst["position"] = len(MODELS[inst["model"]])
        if inst["position"] >= len(MODELS[inst["model"]]):
            inst["status"] = "complete"
            _save()
            return {"ok": True, "process_instance_id": int(instance_id)}
        _save()
        return {"next_task": _next_task_json(instance_id, inst, inst["position"])}


@app.post("/mock/process-instances/{instance_id}/terminate")
def terminate(instance_id: str) -> dict:
    """Testkrog: terminér instansen (som Spiffs terminate)."""
    with _lock:
        _instance(instance_id)["status"] = "terminated"
        _save()
    return {"ok": True}


@app.post("/mock/process-instances/{instance_id}/fail-next-submit")
def fail_next_submit(instance_id: str) -> dict:
    """Testkrog: næste afsendelse fejler instansen."""
    with _lock:
        _instance(instance_id)["fail_next"] = True
        _save()
    return {"ok": True}
