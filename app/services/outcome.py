"""Udfaldet af en opgave i Spiff, fx "Godkendt" eller "Afvist".

Modellen bestemmer udfaldet med ``ui:outcome`` øverst i opgavens uiSchema::

    "ui:outcome": {
      "field": "beslutning",
      "values": {"afvist": {"label": "Afvist", "kind": "negative"}},
      "details": ["f2_sagsnummer"]
    }

``field`` er feltet med beslutningen. ``values`` giver tekst og art pr. værdi; mangler
værdien, bruges valgmulighedens titel og arten ``neutral``. ``details`` er de øvrige
felter, der må vises. Kun felter, modellen nævner her, gemmes.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from app.models.v2 import StepOutcome

logger = logging.getLogger(__name__)

OUTCOME_KEY = "ui:outcome"
_MAX_TEXT = 500


def _property_schema(schema: Any, name: str) -> dict[str, Any]:
    """Feltets skema, også når det er defineret under ``dependencies``, ``allOf`` o.l."""
    if isinstance(schema, dict):
        properties = schema.get("properties")
        found = properties.get(name) if isinstance(properties, dict) else None
        if isinstance(found, dict) and "title" in found:
            return found
        children = list(schema.values())
    elif isinstance(schema, list):
        children = schema
    else:
        return {}
    for child in children:
        if result := _property_schema(child, name):
            return result
    return {}


def _text(value: Any, schema: dict[str, Any]) -> str:
    """Værdien som tekst: valgmulighedens titel, Ja/Nej eller værdien selv."""
    if isinstance(value, list):
        return ", ".join(_text(v, schema.get("items") or {}) for v in value)[:_MAX_TEXT]
    if isinstance(value, bool):
        return "Ja" if value else "Nej"
    for option in schema.get("oneOf") or schema.get("anyOf") or []:
        if isinstance(option, dict) and option.get("const") == value and option.get("title"):
            return str(option["title"])[:_MAX_TEXT]
    return str(value)[:_MAX_TEXT]


def _build(
    definition: dict[str, Any], schema: dict[str, Any], form_data: dict[str, Any], az_ident: str
) -> StepOutcome | None:
    field = definition["field"]
    value = form_data.get(field)
    if value in (None, "", []):
        return None
    shown = (definition.get("values") or {}).get(str(value)) or {}
    details = []
    for name in definition.get("details") or []:
        detail = form_data.get(name)
        if detail in (None, "", []) or isinstance(detail, dict):
            continue
        detail_schema = _property_schema(schema, name)
        details.append(
            {"label": detail_schema.get("title") or name, "value": _text(detail, detail_schema)}
        )
    return StepOutcome(
        value=str(value)[:_MAX_TEXT],
        label=shown.get("label") or _text(value, _property_schema(schema, field)),
        kind=shown.get("kind") or "neutral",
        by=az_ident,
        at=datetime.now(UTC),
        details=details,
    )


def outcome_from_form(
    schema: dict[str, Any], ui_schema: dict[str, Any], form_data: dict[str, Any], az_ident: str
) -> dict[str, Any] | None:
    """Udfaldet til ``process_step_run.outcome``, eller None hvis modellen ikke definerer et.

    En forkert definition logges og giver intet udfald. Den må ikke få afsendelsen til at
    fejle, for opgaven er løst i Spiff.
    """
    definition = (ui_schema or {}).get(OUTCOME_KEY)
    if not definition:
        return None
    try:
        outcome = _build(definition, schema or {}, form_data, az_ident)
    except (AttributeError, KeyError, TypeError, ValidationError) as e:
        logger.warning("Invalid %s in the form: %s", OUTCOME_KEY, type(e).__name__)
        return None
    return outcome.model_dump(mode="json") if outcome else None
