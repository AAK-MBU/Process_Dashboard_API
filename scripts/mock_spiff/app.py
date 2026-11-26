"""Mock af Spiff Arenas REST API: præcis de kald, ``app.integrations.spiff.SpiffClient`` laver.

Modellerne og formularerne står i ``forms.py``. Hver instans gennemløber modellens
tasks i rækkefølge; den første ufuldførte task er READY. Tilstanden ligger i hukommelsen
og gemmes i ``MOCK_SPIFF_STATE_FILE``, hvis den er sat.

    uvicorn app:app --port 8080        # fra scripts/mock_spiff
"""

import json
import os
import re
import threading
import uuid
from datetime import date
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import JSONResponse

try:  # som pakke (tests) eller som script (Docker)
    from .forms import MODELS
except ImportError:  # pragma: no cover
    from forms import MODELS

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


def _task_json(instance_id: str, inst: dict, index: int, full: bool = False) -> dict:
    spec = MODELS[inst["model"]][index]
    position = inst["position"]
    state = "COMPLETED" if index < position else "READY" if index == position else "FUTURE"
    result = {
        "id": _guid(instance_id, spec["id"]),
        "name": spec["id"],
        "title": spec["title"],
        "type": "User Task",
        "state": state,
        "process_instance_id": int(instance_id),
    }
    if full:
        result.update(
            form_schema=spec["schema"], form_ui_schema=spec["ui_schema"], data=inst["data"]
        )
    return result


def _find_task(instance_id: str, task_guid: str) -> tuple[dict, int]:
    inst = _instance(instance_id)
    for index, spec in enumerate(MODELS[inst["model"]]):
        if _guid(instance_id, spec["id"]) == task_guid:
            return inst, index
    raise HTTPException(404, {"error_code": "task_not_found"})


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate(schema: dict, data: dict) -> dict[str, list[str]]:
    """En lille JSON Schema-validering: required, enum, type, date, min/max(Length)."""
    errors: dict[str, list[str]] = {}
    props = schema.get("properties", {})
    for field in schema.get("required", []):
        value = data.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            errors.setdefault(field, []).append("Feltet skal udfyldes.")
    for field, value in data.items():
        rules = props.get(field)
        if rules is None or value is None or value == "":
            continue
        kind = rules.get("type")
        if kind == "string" and not isinstance(value, str):
            errors.setdefault(field, []).append("Skal være tekst.")
        elif kind == "boolean" and not isinstance(value, bool):
            errors.setdefault(field, []).append("Skal være ja eller nej.")
        elif kind == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            errors.setdefault(field, []).append("Skal være et heltal.")
        if "enum" in rules and value not in rules["enum"]:
            errors.setdefault(field, []).append("Vælg en af de mulige værdier.")
        if rules.get("format") == "date" and isinstance(value, str):
            try:
                if not _DATE.match(value):
                    raise ValueError
                date.fromisoformat(value)
            except ValueError:
                errors.setdefault(field, []).append("Skal være en dato (ÅÅÅÅ-MM-DD).")
        if isinstance(value, int) and not isinstance(value, bool):
            if "minimum" in rules and value < rules["minimum"]:
                errors.setdefault(field, []).append(f"Mindst {rules['minimum']}.")
            if "maximum" in rules and value > rules["maximum"]:
                errors.setdefault(field, []).append(f"Højst {rules['maximum']}.")
    return errors


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/v1.0/process-instances/{modified_model}", status_code=201)
def create_instance(modified_model: str) -> dict:
    model, _ = _model(modified_model)
    with _lock:
        instance_id = str(_state["next_id"])
        _state["next_id"] += 1
        _state["instances"][instance_id] = {
            "model": model,
            "position": 0,
            "data": {},
            "status": "not_started",
        }
        _save()
    return {"id": int(instance_id), "process_model_identifier": model, "status": "not_started"}


@app.post("/v1.0/process-instances/{modified_model}/{instance_id}/run")
def run_instance(modified_model: str, instance_id: str, data: dict | None = Body(None)) -> dict:
    _model(modified_model)
    with _lock:
        inst = _instance(instance_id)
        inst["data"].update(data or {})
        inst["status"] = "user_input_required"
        _save()
    return {"id": int(instance_id), "status": inst["status"]}


@app.get("/v1.0/process-instances/{modified_model}/{instance_id}/task-info")
def task_info(modified_model: str, instance_id: str) -> list[dict]:
    _model(modified_model)
    inst = _instance(instance_id)
    return [_task_json(instance_id, inst, i) for i in range(len(MODELS[inst["model"]]))]


@app.get("/v1.0/tasks/{instance_id}/{task_guid}")
def get_task(instance_id: str, task_guid: str) -> dict:
    inst, index = _find_task(instance_id, task_guid)
    return _task_json(instance_id, inst, index, full=True)


@app.put("/v1.0/tasks/{instance_id}/{task_guid}")
def put_task(instance_id: str, task_guid: str, data: dict = Body(default_factory=dict)):
    with _lock:
        inst, index = _find_task(instance_id, task_guid)
        if index != inst["position"]:
            return JSONResponse(
                status_code=409,
                content={"error_code": "task_not_ready", "message": "Tasken er ikke klar."},
            )
        spec = MODELS[inst["model"]][index]
        errors = validate(spec["schema"], data)
        if errors:
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "validation_error",
                    "message": "Formularen indeholder fejl.",
                    "errors": errors,
                },
            )
        inst["data"].update(data)
        inst["position"] += 1
        if inst["position"] >= len(MODELS[inst["model"]]):
            inst["status"] = "complete"
        _save()
    return {"ok": True, "process_instance_id": int(instance_id), "status": inst["status"]}
