"""Formularskemaer fra Spiff, gemt på serveren mellem "Åbn opgave" og "Send".

Når API'et viser en task, gemmes Spiffs ``form_schema`` og ``form_ui_schema`` under
(kørsel, step-run, task-guid). Valideringen ved afsendelse bruger det gemte skema, aldrig
et skema fra klienten. Skemaet lever mindst lige så længe som action-ref'en; mangler det
(udløbet, genstart, en anden worker), hentes det igen fra Spiff.

Lageret ligger i processens hukommelse.
"""

import threading
import time
from dataclasses import dataclass
from typing import Any

from app.core.config import settings


@dataclass(frozen=True)
class CachedForm:
    title: str | None
    schema: dict[str, Any]
    ui_schema: dict[str, Any]


_lock = threading.Lock()
_forms: dict[tuple[int, int, str], tuple[float, CachedForm]] = {}


def _ttl() -> float:
    return settings.ACTION_REF_TTL_SECONDS + 300


def put(run_id: int, step_run_id: int, task_guid: str, form: CachedForm) -> None:
    now = time.monotonic()
    with _lock:
        for key in [k for k, (expires, _) in _forms.items() if expires <= now]:
            del _forms[key]
        _forms[(run_id, step_run_id, task_guid)] = (now + _ttl(), form)


def get(run_id: int, step_run_id: int, task_guid: str) -> CachedForm | None:
    with _lock:
        entry = _forms.get((run_id, step_run_id, task_guid))
        if entry is None or entry[0] <= time.monotonic():
            _forms.pop((run_id, step_run_id, task_guid), None)
            return None
        return entry[1]


def clear() -> None:
    with _lock:
        _forms.clear()
