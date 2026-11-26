"""Formularvalidering i API'et mod RJSF-konformitetssuiten.

Suiten læses fra ``CONFORMANCE_DIR`` (mappen med ``cases/``), ellers fra kopien i
``tests/fixtures/conformance``. Alle valideringscases (alt andet end ``beh-``) skal bestå:
samme ``valid``, præcis de felter i ``expected.errors`` markeret (felter i ``ignorable``
må også være det), og ``errorMessage``-tekster ordret.
"""

import json
import os
from pathlib import Path

import pytest

from app.validation.forms import ROOT, to_error_schema, validate_form

_DIR = Path(
    os.environ.get("CONFORMANCE_DIR")
    or Path(__file__).resolve().parent / "fixtures" / "conformance"
)
CASES = sorted(
    p for p in (_DIR / "cases").glob("*.json") if "operation" not in json.loads(p.read_text())
)


def test_suite_is_complete():
    assert len(CASES) == 37


@pytest.mark.parametrize("path", CASES, ids=[p.stem for p in CASES])
def test_conformance_case(path):
    case = json.loads(path.read_text())
    expected = case["expected"]
    errors = validate_form(
        case["schema"],
        case.get("uiSchema") or {},
        case["formData"],
        extensions=bool(case.get("extensions")),
        today=case.get("today"),
    )
    assert (not errors) == expected["valid"], errors
    flagged = set(errors)
    required = set(expected.get("errors", {}))
    allowed = required | set(expected.get("ignorable", {}))
    assert required <= flagged, f"missing {required - flagged}: {errors}"
    assert flagged <= allowed, f"unexpected {flagged - allowed}: {errors}"
    for field, items in expected.get("errors", {}).items():
        for item in items:
            if item["keyword"] == "errorMessage":
                assert item["message"] in [e.message for e in errors[field]]


def test_error_schema_shape():
    errors = validate_form(
        {
            "type": "object",
            "required": ["a"],
            "properties": {
                "a": {"type": "string"},
                "rater": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"b": {"type": "number"}}},
                },
            },
            "errorMessage": {"required": {"a": "Skriv a"}},
        },
        {},
        {"rater": [{"b": 1}, {"b": "x"}]},
    )
    assert to_error_schema(errors) == {
        "__errors": ["Skriv a"],
        "rater": {"1": {"b": {"__errors": ["Skal være et tal."]}}},
    }
    assert ROOT in errors


def test_empty_strings_count_as_missing():
    schema = {"type": "object", "required": ["navn"], "properties": {"navn": {"type": "string"}}}
    assert set(validate_form(schema, {}, {"navn": ""})) == {"navn"}
    assert validate_form(schema, {}, {"navn": "Hans"}) == {}


def test_errormessage_string_replaces_subschema_errors_once():
    schema = {
        "type": "object",
        "properties": {
            "vaerge": {
                "type": "object",
                "required": ["navn", "tlf"],
                "properties": {"navn": {"type": "string"}, "tlf": {"type": "string"}},
                "errorMessage": "Udfyld værgen",
            }
        },
    }
    errors = validate_form(schema, {}, {"vaerge": {}})
    assert {k: [e.message for e in v] for k, v in errors.items()} == {"vaerge": ["Udfyld værgen"]}


def test_today_uses_danish_date(monkeypatch):
    import app.validation.forms as forms

    monkeypatch.setattr(forms, "today_in_denmark", lambda: "2026-11-01")
    schema = {
        "type": "object",
        "properties": {"d": {"type": "string", "format": "date", "minimumDate": "today"}},
    }
    assert set(validate_form(schema, {}, {"d": "2026-10-31"})) == {"d"}
    assert validate_form(schema, {}, {"d": "2026-11-01"}) == {}
