"""Signerede referencer til handlinger i API v2 (kontraktens afsnit 6).

En ``ref`` er en HS256-JWT signeret med ``ACTION_REF_SECRET``. Den binder handlingen
til kørsel, step-run, handlingstype, eventuel Spiff-task og den bruger, den blev udstedt
til, så BFF'en og frontend kun kan sende den uændret tilbage.
"""

import time
from dataclasses import dataclass
from enum import Enum

from jose import JWTError, jwt

from app.core.config import settings

_ALGORITHM = "HS256"
_AUDIENCE = "pov-api-v2-action"


class ActionKind(str, Enum):
    OPEN_TASK = "open_task"
    SUBMIT_TASK = "submit_task"
    RERUN = "rerun"


class InvalidActionRef(Exception):
    """Ref'en er ugyldig, udløbet, til en anden bruger, eller hemmeligheden mangler."""


@dataclass(frozen=True)
class ActionRef:
    run_id: int
    step_run_id: int
    kind: ActionKind
    sub: str
    task_guid: str | None = None


def _secret() -> str:
    if not settings.ACTION_REF_SECRET:
        raise InvalidActionRef("ACTION_REF_SECRET is not configured")
    return settings.ACTION_REF_SECRET


def sign_action_ref(ref: ActionRef, ttl_seconds: int | None = None) -> str:
    """Signér en ref, der udløber efter ``ttl_seconds`` (standard ``ACTION_REF_TTL_SECONDS``)."""
    now = int(time.time())
    claims = {
        "aud": _AUDIENCE,
        "sub": ref.sub,
        "run_id": ref.run_id,
        "step_run_id": ref.step_run_id,
        "kind": ref.kind.value,
        "iat": now,
        "exp": now + (ttl_seconds or settings.ACTION_REF_TTL_SECONDS),
    }
    if ref.task_guid:
        claims["task_guid"] = ref.task_guid
    return jwt.encode(claims, _secret(), algorithm=_ALGORITHM)


def verify_action_ref(token: str, az_ident: str) -> ActionRef:
    """Verificér en ref udstedt til ``az_ident``.

    Raises:
        InvalidActionRef: Ved forkert signatur, udløb, ukendt type eller anden bruger
    """
    try:
        claims = jwt.decode(token, _secret(), algorithms=[_ALGORITHM], audience=_AUDIENCE)
        ref = ActionRef(
            run_id=int(claims["run_id"]),
            step_run_id=int(claims["step_run_id"]),
            kind=ActionKind(claims["kind"]),
            sub=str(claims["sub"]),
            task_guid=claims.get("task_guid"),
        )
    except (JWTError, KeyError, ValueError, TypeError) as e:
        raise InvalidActionRef("Invalid action ref") from e
    if ref.sub != az_ident:
        raise InvalidActionRef("Action ref was issued to another user")
    if ref.kind in (ActionKind.OPEN_TASK, ActionKind.SUBMIT_TASK) and not ref.task_guid:
        raise InvalidActionRef("Action ref has no task")
    return ref
