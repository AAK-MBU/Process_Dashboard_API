"""Klient til Spiff Arena (procesmotoren bag workflows i API v2).

Stierne ligger samlet i ``SpiffPaths`` og følger Spiff Arenas REST API (``/v1.0``), så
vidt det kendes. **De skal verificeres mod en rigtig Spiff-installation**; den lokale
mock (``scripts/mock_spiff``) implementerer præcis det, klienten kalder.

Godkendelse: enten et statisk bearer-token (``SPIFF_TOKEN``) eller client credentials
(``SPIFF_CLIENT_ID``/``SPIFF_CLIENT_SECRET``) mod ``SPIFF_TOKEN_URL``. Uden nogen af dem
sendes kaldene uden ``Authorization``.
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

    @staticmethod
    def task(instance_id: str, task_guid: str) -> str:
        return f"/v1.0/tasks/{instance_id}/{task_guid}"


class SpiffError(Exception):
    """Spiff svarede ikke, eller svarede med en uventet fejl."""


class SpiffValidationError(Exception):
    """Spiff afviste task-data. ``errors`` er felt → fejltekster (``""`` = hele formularen)."""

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

    @property
    def is_ready_human_task(self) -> bool:
        ready = (self.state or "").upper() in _READY_STATES
        return ready and (self.type is None or self.type in _HUMAN_TASK_TYPES)


def _task_from_json(raw: dict[str, Any]) -> SpiffTask:
    """Normalisér Spiffs task-JSON. Spiff-versioner bruger lidt forskellige feltnavne."""
    guid = raw.get("guid") or raw.get("task_guid") or raw.get("id")
    spec = raw.get("bpmn_identifier") or raw.get("task_spec") or raw.get("name")
    if not guid or not spec:
        raise SpiffError("Spiff task without id or BPMN identifier")
    return SpiffTask(
        guid=str(guid),
        task_spec=str(spec),
        title=raw.get("title") or raw.get("bpmn_name"),
        state=raw.get("state"),
        type=raw.get("type") or raw.get("typename"),
        form_schema=raw.get("form_schema") or {},
        form_ui_schema=raw.get("form_ui_schema") or {},
        data=raw.get("data") or {},
    )


def _validation_errors(body: Any) -> SpiffValidationError:
    """Lav Spiffs fejlsvar om til felt → fejltekster."""
    message = "Spiff rejected the task data"
    errors: dict[str, list[str]] = {}
    if isinstance(body, dict):
        message = str(body.get("message") or message)
        raw = body.get("errors")
        if isinstance(raw, dict):
            for key, value in raw.items():
                errors[str(key)] = (
                    [str(v) for v in value] if isinstance(value, list) else [str(value)]
                )
        elif isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    key = str(item.get("field") or item.get("property") or "")
                    errors.setdefault(key, []).append(str(item.get("message") or message))
    if not errors:
        errors[""] = [message]
    return SpiffValidationError(message, errors)


class SpiffClient:
    """Synkron klient. ``http`` kan erstattes (fx en TestClient mod mock-Spiff)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        token_url: str | None = None,
        timeout: float = 10.0,
        http: httpx.Client | None = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self._static_token = token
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
            client_id=settings.SPIFF_CLIENT_ID,
            client_secret=settings.SPIFF_CLIENT_SECRET,
            token_url=settings.SPIFF_TOKEN_URL,
            timeout=settings.SPIFF_TIMEOUT_SECONDS,
        )

    # --- Transport ---------------------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        if self._static_token:
            return {"Authorization": f"Bearer {self._static_token}"}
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
            raise SpiffError(f"Spiff request failed: {type(e).__name__}") from e

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        if response.status_code >= 400:
            raise SpiffError(f"Spiff answered {response.status_code}")
        try:
            return response.json()
        except ValueError as e:
            raise SpiffError("Spiff answered with invalid JSON") from e

    # --- Operationer -------------------------------------------------------------

    def start_instance(self, model: str, data: dict[str, Any]) -> str:
        """Opret og kør en procesinstans af ``model``. Returnerer instansens id."""
        created = self._json(self._request("POST", SpiffPaths.create_instance(model)))
        instance_id = str(created.get("id") or created.get("process_instance_id") or "")
        if not instance_id:
            raise SpiffError("Spiff did not return a process instance id")
        self._json(self._request("POST", SpiffPaths.run_instance(model, instance_id), json=data))
        return instance_id

    def list_ready_tasks(self, model: str, instance_id: str) -> list[SpiffTask]:
        """Instansens tasks, der venter på en person (READY user/manual tasks)."""
        body = self._json(self._request("GET", SpiffPaths.instance_tasks(model, instance_id)))
        items = body if isinstance(body, list) else body.get("results", [])
        tasks = [_task_from_json(item) for item in items if isinstance(item, dict)]
        return [task for task in tasks if task.is_ready_human_task]

    def get_task(self, instance_id: str, task_guid: str) -> SpiffTask:
        """En task med formularskema, UI-skema og data."""
        return _task_from_json(
            self._json(self._request("GET", SpiffPaths.task(instance_id, task_guid)))
        )

    def put_task(self, instance_id: str, task_guid: str, data: dict[str, Any]) -> None:
        """Send formulardata og fuldfør tasken.

        Raises:
            SpiffValidationError: Hvis Spiff afviser data (400/422)
            SpiffError: Ved andre fejl
        """
        response = self._request("PUT", SpiffPaths.task(instance_id, task_guid), json=data)
        if response.status_code in (400, 422):
            try:
                body = response.json()
            except ValueError:
                body = None
            raise _validation_errors(body)
        if response.status_code >= 400:
            raise SpiffError(f"Spiff answered {response.status_code}")


_client: SpiffClient | None = None


def get_spiff_client() -> SpiffClient:
    """FastAPI-dependency: én klient pr. proces. Erstattes i test via dependency_overrides."""
    global _client
    if _client is None:
        _client = SpiffClient.from_settings()
    return _client
