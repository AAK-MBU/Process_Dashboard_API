"""Klient til Spiff Arena (procesmotoren bag workflows i API v2).

Stierne ligger samlet i ``SpiffPaths`` og er tjekket mod ``api.yml`` i
spiffworkflow-backend (``ghcr.io/sartography/spiffworkflow-backend:main-latest``). Den
lokale mock (``scripts/mock_spiff``) implementerer præcis det, klienten kalder.

En instans startes med data via en beskedstart (``POST /v1.0/messages/{besked}``; hele
body'en sendes til modellens message start event). ``create`` + ``run`` bruges kun, når
workflowtypen ikke har et beskednavn, for Spiff ignorerer body'en i de to kald.

Spiff validerer ikke task-data ved ``PUT``, medmindre
``SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA=true``; så svarer den 400
med ``error_code`` ``task_data_validation_error`` og én engelsk tekst. API'et validerer
derfor selv (``app/validation/forms.py``) før ``PUT``.

Godkendelse, i prioriteret rækkefølge: et statisk bearer-token (``SPIFF_TOKEN``), en
servicekontos API-nøgle (``SPIFF_API_KEY``, sendes som ``SpiffWorkflow-Api-Key``) eller
client credentials (``SPIFF_CLIENT_ID``/``SPIFF_CLIENT_SECRET``) mod ``SPIFF_TOKEN_URL``.
"""

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import settings

# Task-tilstand og -typer, der betyder "venter på en person".
_READY_STATES = {"READY"}
_HUMAN_TASK_TYPES = {"User Task", "Manual Task", "UserTask", "ManualTask"}


class SpiffPaths:
    """Spiff Arenas stier. Model-id'er sendes "modificeret": ``/`` erstattes af ``:``."""

    @staticmethod
    def modified(model: str) -> str:
        return model.replace("/", ":")

    @classmethod
    def create_instance(cls, model: str) -> str:
        return f"/v1.0/process-instances/{cls.modified(model)}"

    @classmethod
    def run_instance(cls, model: str, instance_id: str) -> str:
        return f"/v1.0/process-instances/{cls.modified(model)}/{instance_id}/run"

    @classmethod
    def instance_tasks(cls, model: str, instance_id: str) -> str:
        return f"/v1.0/process-instances/{cls.modified(model)}/{instance_id}/task-info"

    @classmethod
    def instance(cls, model: str, instance_id: str) -> str:
        return f"/v1.0/process-instances/{cls.modified(model)}/{instance_id}"

    @staticmethod
    def task(instance_id: str, task_guid: str) -> str:
        return f"/v1.0/tasks/{instance_id}/{task_guid}"

    @classmethod
    def message(cls, message_name: str) -> str:
        return f"/v1.0/messages/{cls.modified(message_name)}"

    @classmethod
    def message_form(cls, message_name: str) -> str:
        """Startformularen på beskedens message start event. Kræver ``read`` på
        ``/public/*`` (Spiffs BASIC-makro) for servicekontoen."""
        return f"/v1.0/public/messages/form/{cls.modified(message_name)}"


class SpiffError(Exception):
    """Spiff svarede ikke, eller svarede med en uventet fejl."""


class SpiffTaskError(SpiffError):
    """Spiff afviste afsendelsen af en task med en fejl (fx fordi procesinstansen fejlede)."""

    def __init__(self, status_code: int, error_code: str | None, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


class SpiffValidationError(Exception):
    """Spiff afviste task-data (``task_data_validation_error``).

    ``errors`` er felt → fejltekster; Spiffs ene tekst ligger på roden (``""``).
    """

    def __init__(self, message: str, errors: dict[str, list[str]]):
        super().__init__(message)
        self.message = message
        self.errors = errors


@dataclass
class SpiffTask:
    guid: str
    task_spec: str  # BPMN-id'et på tasken, matches mod process_step.meta.spiff_task_spec
    title: str | None = None
    state: str | None = None
    type: str | None = None
    form_schema: dict[str, Any] = field(default_factory=dict)
    form_ui_schema: dict[str, Any] = field(default_factory=dict)
    data: dict[str, Any] = field(default_factory=dict)
    last_state_change: float | None = None

    @property
    def is_ready_human_task(self) -> bool:
        ready = (self.state or "").upper() in _READY_STATES
        return ready and (self.type is None or self.type in _HUMAN_TASK_TYPES)


# Uden "synchronous" kan Spiff svare, før instansen er nået til næste opgave: den stopper
# foran automatiske trin og start-events med instructionsForEndUser, og et baggrundsjob
# kører videre senere (med Celery lægges instansen i kø). API'et læser opgaver og status
# lige efter kaldet, så Spiff skal køre helt frem først.
_SYNCHRONOUS = {"execution_mode": "synchronous"}


def _task_from_json(raw: dict[str, Any]) -> SpiffTask:
    """Normalisér Spiffs task-JSON.

    ``task-info`` har ``bpmn_identifier`` og ``bpmn_name``. ``GET /tasks/...`` har i stedet
    BPMN-id'et i ``properties_json.task_spec`` og navnet i ``name_for_display``.
    """
    guid = raw.get("guid") or raw.get("task_guid") or raw.get("id")
    properties = raw.get("properties_json") or {}
    spec = (
        raw.get("bpmn_identifier")
        or raw.get("task_spec")
        or raw.get("name")
        or properties.get("task_spec")
    )
    if not guid or not spec:
        raise SpiffError("Spiff task without id or BPMN identifier")
    changed = properties.get("last_state_change") if isinstance(properties, dict) else None
    return SpiffTask(
        guid=str(guid),
        task_spec=str(spec),
        title=raw.get("title") or raw.get("bpmn_name") or raw.get("name_for_display"),
        state=raw.get("state"),
        type=raw.get("type") or raw.get("typename"),
        form_schema=raw.get("form_schema") or {},
        form_ui_schema=raw.get("form_ui_schema") or {},
        data=raw.get("data") or {},
        last_state_change=float(changed) if isinstance(changed, int | float) else None,
    )


def _error_body(response: httpx.Response) -> tuple[str | None, str]:
    """(error_code, message) fra et fejlsvar fra Spiff."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        return body.get("error_code"), str(
            body.get("message") or f"Spiff answered {response.status_code}"
        )
    return None, f"Spiff answered {response.status_code}"


class SpiffClient:
    """Synkron klient. ``http`` kan erstattes (fx en TestClient mod mock-Spiff)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        token: str | None = None,
        api_key: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        token_url: str | None = None,
        timeout: float = 10.0,
        http: httpx.Client | None = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self._static_token = token
        self._api_key = api_key
        self._client_id = client_id
        self._client_secret = client_secret
        self._token_url = token_url
        self._token: tuple[str, float] | None = None
        self._http = http or httpx.Client(timeout=timeout)

    @classmethod
    def from_settings(cls) -> "SpiffClient":
        return cls(
            settings.SPIFF_URL,
            token=settings.SPIFF_TOKEN,
            api_key=settings.SPIFF_API_KEY,
            client_id=settings.SPIFF_CLIENT_ID,
            client_secret=settings.SPIFF_CLIENT_SECRET,
            token_url=settings.SPIFF_TOKEN_URL,
            timeout=settings.SPIFF_TIMEOUT_SECONDS,
        )

    # --- Transport ---------------------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        if self._static_token:
            return {"Authorization": f"Bearer {self._static_token}"}
        if self._api_key:
            return {"SpiffWorkflow-Api-Key": self._api_key}
        if self._client_id and self._client_secret and self._token_url:
            if not self._token or self._token[1] <= time.time():
                try:
                    response = self._http.post(
                        self._token_url,
                        data={
                            "grant_type": "client_credentials",
                            "client_id": self._client_id,
                            "client_secret": self._client_secret,
                        },
                    )
                    response.raise_for_status()
                    body = response.json()
                except (httpx.HTTPError, ValueError) as e:
                    raise SpiffError("Could not get a Spiff access token") from e
                expires_in = float(body.get("expires_in", 300))
                self._token = (body["access_token"], time.time() + max(expires_in - 30, 10))
            return {"Authorization": f"Bearer {self._token[0]}"}
        return {}

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        if not self.base_url:
            raise SpiffError("SPIFF_URL is not configured")
        try:
            return self._http.request(
                method, self.base_url + path, headers=self._auth_headers(), **kwargs
            )
        except httpx.HTTPError as e:
            raise SpiffError(f"Spiff request failed: {type(e).__name__}: {e}") from e

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        if response.status_code >= 400:
            raise SpiffError(f"Spiff answered {response.status_code}")
        try:
            return response.json()
        except ValueError as e:
            raise SpiffError("Spiff answered with invalid JSON") from e

    # --- Operationer -------------------------------------------------------------

    def start_instance(
        self, model: str, data: dict[str, Any], message_name: str | None = None
    ) -> str:
        """Start en procesinstans med ``data``. Returnerer instansens id.

        Med ``message_name`` sendes data som besked til modellens message start event
        (``200 {"task_data", "process_instance": {"id", ...}}``). Uden beskednavn oprettes og
        køres instansen; Spiff ignorerer da data.
        """
        if message_name:
            response = self._request(
                "POST", SpiffPaths.message(message_name), json=data, params=_SYNCHRONOUS
            )
            if response.status_code == 202:
                raise SpiffError("Spiff buffered the start message without starting an instance")
            body = self._json(response)
            instance = body.get("process_instance") if isinstance(body, dict) else None
            instance_id = str((instance or {}).get("id") or "")
            if not instance_id:
                raise SpiffError("Spiff did not return a process instance for the start message")
            return instance_id
        created = self._json(self._request("POST", SpiffPaths.create_instance(model)))
        instance_id = str(created.get("id") or created.get("process_instance_id") or "")
        if not instance_id:
            raise SpiffError("Spiff did not return a process instance id")
        self._json(
            self._request("POST", SpiffPaths.run_instance(model, instance_id), params=_SYNCHRONOUS)
        )
        return instance_id

    def start_form(self, message_name: str) -> dict[str, Any] | None:
        """Startformularen på beskedens message start event, eller None, hvis eventet
        ikke har en formular.

        Returns:
            ``{"form_schema": dict, "form_ui_schema": dict}`` eller None

        Raises:
            SpiffError: Spiff fejlede, eller ingen model venter på beskeden
        """
        body = self._json(self._request("GET", SpiffPaths.message_form(message_name)))
        form = body.get("form") if isinstance(body, dict) else None
        schema = form.get("form_schema") if isinstance(form, dict) else None
        if not isinstance(schema, dict) or not schema:
            return None
        ui_schema = form.get("form_ui_schema")
        return {
            "form_schema": schema,
            "form_ui_schema": ui_schema if isinstance(ui_schema, dict) else {},
        }

    def instance_status(self, model: str, instance_id: str) -> str | None:
        """Procesinstansens status (fx ``user_input_required``, ``complete``, ``error``)."""
        body = self._json(self._request("GET", SpiffPaths.instance(model, instance_id)))
        return str(body.get("status")) if isinstance(body, dict) and body.get("status") else None

    def list_tasks(self, model: str, instance_id: str) -> list[SpiffTask]:
        """Instansens tasks med tilstand fra ``task-info`` (Spiff udelader LIKELY/MAYBE),
        ældste tilstandsskift først."""
        body = self._json(self._request("GET", SpiffPaths.instance_tasks(model, instance_id)))
        items = body if isinstance(body, list) else body.get("results", [])
        tasks = [_task_from_json(item) for item in items if isinstance(item, dict)]
        return sorted(tasks, key=lambda t: t.last_state_change or 0.0)

    def list_ready_tasks(self, model: str, instance_id: str) -> list[SpiffTask]:
        """Instansens tasks, der venter på en person (READY user/manual tasks)."""
        return [task for task in self.list_tasks(model, instance_id) if task.is_ready_human_task]

    def get_task(self, instance_id: str, task_guid: str) -> SpiffTask:
        """En task med formularskema, UI-skema og data.

        Uden ``with_form_data`` udelader Spiff alle tre.
        """
        response = self._request(
            "GET", SpiffPaths.task(instance_id, task_guid), params={"with_form_data": "true"}
        )
        return _task_from_json(self._json(response))

    def put_task(self, instance_id: str, task_guid: str, data: dict[str, Any]) -> Any:
        """Send formulardata og fuldfør tasken. Returnerer Spiffs svar (næste task).

        Raises:
            SpiffValidationError: 400 med ``task_data_validation_error``
            SpiffTaskError: Andre fejlsvar med en fejlbeskrivelse
            SpiffError: Ingen forbindelse
        """
        response = self._request(
            "PUT", SpiffPaths.task(instance_id, task_guid), json=data, params=_SYNCHRONOUS
        )
        if response.status_code >= 400:
            error_code, message = _error_body(response)
            if error_code == "task_data_validation_error":
                raise SpiffValidationError(message, {"": [message]})
            raise SpiffTaskError(response.status_code, error_code, message)
        try:
            return response.json()
        except ValueError:
            return None


_client: SpiffClient | None = None


def get_spiff_client() -> SpiffClient:
    """FastAPI-dependency: én klient pr. proces. Erstattes i test via dependency_overrides."""
    global _client
    if _client is None:
        _client = SpiffClient.from_settings()
    return _client
