"""Validering af formulardata mod et RJSF-formularskema, før data sendes til Spiff.

Referencen er RJSF 6.5 med ``@rjsf/validator-ajv8`` sat op som i Spiff Arena (JSON Schema
draft-07, ajv-formats, ajv-errors og Spiffs ``data-url``-format) plus Spiffs egne regler
fra frontendens ``CustomForm.tsx``. Konformitetssuiten (``tests/fixtures/conformance``)
er facit.

- Standardvalidering: ``jsonschema.Draft7Validator`` med egne formatkontroller (date,
  time, date-time, email, data-url som ajv-formats/Spiff) og nøgleordene
  ``formatMinimum``/``formatMaximum``. Alle fejl samles (``iter_errors``), også fejlene inde
  i ``oneOf``/``anyOf``.
- ``errorMessage`` følger ajv-errors: en tekst erstatter alle fejl i skemaet og dets
  underskemaer; et objekt erstatter fejl pr. nøgleord (``required`` og ``properties`` også
  pr. felt, ``_`` for resten). Teksten bruges ordret.
- Spiffs udvidelser (``extensions=True``): obligatorisk boolean skal være ``true``
  (undtagen ``ui:widget`` ≠ checkbox), ``minimumDate``/``maximumDate`` med ``today``,
  ``field:<navn>`` og ``field:<navn>:end`` (faste datoer ignoreres, "i dag" er dansk tid),
  ``date-range`` (startdatoen gælder) og ``numeric-range``.

Resultatet er fejl pr. feltsti (``vaerge.navn``, ``rater.1.beloeb``, ``(root)``), som
``to_error_schema`` gør til RJSF's ErrorSchema. Felter med værdien ``""`` behandles som
tomme, som RJSF gør, før den validerer.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import jsonschema
from jsonschema import Draft7Validator, FormatChecker
from jsonschema.exceptions import ValidationError

ROOT = "(root)"
_COPENHAGEN = ZoneInfo("Europe/Copenhagen")
_DATE_RANGE_DELIMITER = ":::"


@dataclass(frozen=True)
class FieldError:
    keyword: str
    message: str


FormErrors = dict[str, list[FieldError]]


# --- Formater (som ajv-formats i "full"-tilstand og Spiffs data-url) ----------------------

_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TIME = re.compile(
    r"^([01]\d|2[0-3]):([0-5]\d):([0-5]\d|60)(\.\d+)?(z|[+-]([01]\d|2[0-3]):?([0-5]\d))?$", re.I
)
_DATE_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[t\s](.+)$", re.I)
_TIME_WITH_ZONE = re.compile(
    r"^([01]\d|2[0-3]):([0-5]\d):([0-5]\d|60)(\.\d+)?(z|[+-]([01]\d|2[0-3])(:?[0-5]\d)?)$", re.I
)
_EMAIL = re.compile(
    r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$",
    re.I,
)
_DATA_URL = re.compile(
    r"^data:([a-z]+/[a-z0-9-+.]+)?(?:;[^;=]+=[^;]*)*;(?:name=(.*);)?base64,(.*)$"
)

_format_checker = FormatChecker(formats=())


def _is_date(value: Any) -> bool:
    if not isinstance(value, str):
        return True
    if not _DATE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


@_format_checker.checks("date")
def _check_date(value: Any) -> bool:
    return _is_date(value)


@_format_checker.checks("time")
def _check_time(value: Any) -> bool:
    return not isinstance(value, str) or bool(_TIME.match(value))


@_format_checker.checks("date-time")
def _check_date_time(value: Any) -> bool:
    if not isinstance(value, str):
        return True
    match = _DATE_TIME.match(value)
    return bool(match) and _is_date(match.group(1)) and bool(_TIME_WITH_ZONE.match(match.group(2)))


@_format_checker.checks("email")
def _check_email(value: Any) -> bool:
    return not isinstance(value, str) or bool(_EMAIL.match(value))


@_format_checker.checks("data-url")
def _check_data_url(value: Any) -> bool:
    return not isinstance(value, str) or bool(_DATA_URL.match(value))


def _format_limit(compare, keyword: str):
    def check(validator, limit, instance, schema):
        if not isinstance(instance, str) or schema.get("format") not in ("date", "date-time"):
            return
        if schema.get("format") == "date" and not _is_date(instance):
            return  # formatfejlen meldes af format
        if not compare(instance, str(limit)):
            yield ValidationError(f"{instance!r} should be {keyword} {limit}", validator=keyword)

    return check


_Validator = jsonschema.validators.extend(
    Draft7Validator,
    {
        "formatMinimum": _format_limit(lambda a, b: a >= b, "formatMinimum"),
        "formatMaximum": _format_limit(lambda a, b: a <= b, "formatMaximum"),
    },
)


# --- Danske standardtekster ------------------------------------------------------------

_TYPE_DA = {
    "string": "tekst",
    "number": "et tal",
    "integer": "et heltal",
    "boolean": "ja eller nej",
    "null": "tom",
    "object": "et objekt",
    "array": "en liste",
}
_FORMAT_DA = {
    "date": "en dato (ÅÅÅÅ-MM-DD)",
    "time": "et klokkeslæt (TT:MM:SS)",
    "date-time": "et tidspunkt med dato og tid",
    "email": "en e-mailadresse",
    "data-url": "en vedhæftet fil",
    "uri": "en webadresse",
}


def _message(error: ValidationError) -> str:
    keyword, value = error.validator, error.validator_value
    if keyword == "required":
        return "Feltet skal udfyldes."
    if keyword == "type":
        types = value if isinstance(value, list) else [value]
        return "Skal være " + " eller ".join(_TYPE_DA.get(t, t) for t in types) + "."
    if keyword == "minLength":
        return f"Skal være mindst {value} tegn."
    if keyword == "maxLength":
        return f"Må højst være {value} tegn."
    if keyword == "pattern":
        return "Har ikke det rigtige format."
    if keyword == "format":
        return f"Skal være {_FORMAT_DA.get(value, value)}."
    if keyword == "minimum":
        return f"Skal være mindst {value}."
    if keyword == "maximum":
        return f"Må højst være {value}."
    if keyword == "exclusiveMinimum":
        return f"Skal være større end {value}."
    if keyword == "exclusiveMaximum":
        return f"Skal være mindre end {value}."
    if keyword in ("enum", "const", "oneOf", "anyOf"):
        return "Vælg en af de mulige værdier."
    if keyword == "minItems":
        return f"Vælg mindst {value}."
    if keyword == "maxItems":
        return f"Vælg højst {value}."
    if keyword == "uniqueItems":
        return "Værdierne skal være forskellige."
    if keyword == "formatMinimum":
        return f"Skal være {value} eller senere."
    if keyword == "formatMaximum":
        return f"Skal være {value} eller tidligere."
    return error.message


# --- Hjælpere ------------------------------------------------------------------------


def _path_key(parts) -> str:
    parts = [str(p) for p in parts]
    return ".".join(parts) if parts else ROOT


def _strip_empty(value: Any, schema: Any = None) -> Any:
    """Fjern felter med ``""``, som RJSF gør med tomme tekstfelter.

    Et felt med ``"type": "null"`` beholder ``""``, så typefejlen meldes som i RJSF.
    """
    schema = schema if isinstance(schema, dict) else {}
    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        result = {}
        for key, item in value.items():
            sub = props.get(key) if isinstance(props.get(key), dict) else {}
            if item == "" and sub.get("type") != "null":
                continue
            result[key] = _strip_empty(item, sub)
        return result
    if isinstance(value, list):
        items = schema.get("items")
        return [_strip_empty(v, items) for v in value]
    return value


def _missing_property(error: ValidationError) -> str | None:
    """Det manglende felt i en required-fejl."""
    if isinstance(error.validator_value, list):
        for prop in error.validator_value:
            if error.message.startswith(repr(prop)):
                return str(prop)
        if isinstance(error.instance, dict):
            for prop in error.validator_value:
                if prop not in error.instance:
                    return str(prop)
    return None


def _flatten(errors) -> list[ValidationError]:
    """Fejl inklusive dem inde i oneOf/anyOf (som ajv melder alle grenes fejl)."""
    result = []
    for error in errors:
        result.append(error)
        if error.context:
            result.extend(_flatten(error.context))
    return result


# Nøgleord, hvis underskema gælder et barn af instansen (navnet står i skemastien).
_CHILD_BY_NAME = {"properties", "patternProperties"}


def _ancestors(schema: Any, error: ValidationError):
    """Skemaerne langs fejlens skemasti: (skema, antal stisegmenter, instanssti)."""
    schema_path = list(error.absolute_schema_path)
    instance_path = list(error.absolute_path)
    node, consumed, result = schema, [], [(schema, 0, [])]
    i = 0
    while i < len(schema_path) - 1 and isinstance(node, dict | list):
        segment = schema_path[i]
        if isinstance(node, list):
            node = node[segment] if isinstance(segment, int) and segment < len(node) else None
            i += 1
        elif segment in _CHILD_BY_NAME and i + 1 < len(schema_path):
            name = schema_path[i + 1]
            node = node.get(segment, {}).get(name)
            if segment == "properties":
                consumed = consumed + [name]
            elif len(instance_path) > len(consumed):
                consumed = consumed + [instance_path[len(consumed)]]
            i += 2
        elif segment in ("items", "additionalProperties", "additionalItems", "contains"):
            node = node.get(segment)
            if isinstance(node, list) and i + 1 < len(schema_path):
                node = node[schema_path[i + 1]]
                i += 1
            if len(instance_path) > len(consumed):
                consumed = consumed + [instance_path[len(consumed)]]
            i += 1
        elif segment == "dependencies" and i + 1 < len(schema_path):
            node = node.get(segment, {}).get(schema_path[i + 1])
            i += 2
        else:
            node = node.get(segment) if isinstance(node, dict) else None
            i += 1
        if isinstance(node, dict):
            result.append((node, i, consumed))
    return result


def _error_message_for(schema: Any, error: ValidationError) -> tuple[str, list] | None:
    """(tekst, instanssti) fra den inderste ``errorMessage``, der dækker fejlen, eller None."""
    schema_path = list(error.absolute_schema_path)
    for node, depth, instance_prefix in reversed(_ancestors(schema, error)):
        em = node.get("errorMessage")
        if em is None:
            continue
        if isinstance(em, str):
            return em, instance_prefix
        if not isinstance(em, dict):
            continue
        direct = len(schema_path) == depth + 1  # nøgleordet står direkte i dette skema
        keyword = error.validator
        if direct and keyword in em:
            target = em[keyword]
            if isinstance(target, str):
                return target, instance_prefix
            if isinstance(target, dict) and keyword == "required":
                prop = _missing_property(error)
                if prop in target:
                    return str(target[prop]), instance_prefix
        child = schema_path[depth] if len(schema_path) > depth else None
        if child == "properties" and isinstance(em.get("properties"), dict):
            prop = schema_path[depth + 1]
            if prop in em["properties"]:
                return str(em["properties"][prop]), instance_prefix + [prop]
        if isinstance(em.get("_"), str):
            return em["_"], instance_prefix
    return None


# --- Spiffs udvidelser ---------------------------------------------------------------


def _parse_day(value: str) -> str | None:
    """'ÅÅÅÅ-MM-DD' fra en dato eller et tidspunkt; None hvis den ikke kan læses."""
    text = value.strip()
    try:
        if _DATE.match(text):
            return date.fromisoformat(text).isoformat()
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(ZoneInfo("UTC"))
    return parsed.date().isoformat()


class _SpiffExtensions:
    def __init__(self, errors: FormErrors, today: str):
        self.errors = errors
        self.today = today

    def add(self, path: list, message: str) -> None:
        self.errors.setdefault(_path_key(path), []).append(FieldError("custom", message))

    def run(self, schema: dict, ui_schema: dict, data: Any, path: list) -> None:
        schema_to_use = schema.get("items", schema) if isinstance(schema, dict) else {}
        ui = ui_schema or {}
        if isinstance(ui, dict) and "items" in ui:
            ui = ui["items"]
        if not isinstance(schema_to_use, dict) or not isinstance(
            schema_to_use.get("properties"), dict
        ):
            return
        if not isinstance(data, dict):
            return
        required = schema_to_use.get("required") or []
        for key, meta in schema_to_use["properties"].items():
            if not isinstance(meta, dict):
                continue
            field_ui = ui.get(key) if isinstance(ui, dict) else None
            field_path = path + [key]
            if "minimumDate" in meta:
                self._dates("minimum", data, key, meta["minimumDate"], schema_to_use, field_path)
            if "maximumDate" in meta:
                self._dates("maximum", data, key, meta["maximumDate"], schema_to_use, field_path)
            if meta.get("type") == "boolean":
                widget = field_ui.get("ui:widget") if isinstance(field_ui, dict) else None
                if (
                    (widget is None or widget == "checkbox")
                    and key in required
                    and data.get(key) is not True
                ):
                    self.add(field_path, "Skal være markeret.")
            if isinstance(field_ui, dict) and field_ui.get("ui:field") == "numeric-range":
                self._numeric_range(data.get(key), key in required, meta, field_path)
            value = data.get(key)
            if value:
                items = value if isinstance(value, list) else [value]
                for index, item in enumerate(items):
                    item_path = field_path + [index] if isinstance(value, list) else field_path
                    self.run(meta, field_ui, item, item_path)

    def _dates(self, kind: str, data: dict, key: str, rule: Any, schema: dict, path: list) -> None:
        value = data.get(key)
        if not value or not isinstance(rule, str):
            return
        if isinstance(value, str):
            value = value.split(_DATE_RANGE_DELIMITER)[0]
        day = _parse_day(str(value))
        if day is None:
            return  # formatfejlen meldes af standardvalideringen
        for check in rule.split(","):
            check = check.strip()
            if check == "today":
                if kind == "minimum" and self.today > day:
                    self.add(path, "Datoen må tidligst være i dag.")
                elif kind == "maximum" and self.today < day:
                    self.add(path, "Datoen må senest være i dag.")
            elif check.startswith("field:"):
                self._compare_field(kind, data, check, day, schema, path)

    def _compare_field(self, kind, data, check, day, schema, path) -> None:
        parts = check.split(":")
        other = parts[1] if len(parts) > 1 else ""
        start_or_end = parts[2] if len(parts) > 2 else None
        if other not in data:
            self.add(path, f"Skal sammenlignes med '{other}', som ikke har en værdi.")
            return
        raw = data.get(other)
        if not raw:
            self.add(path, f"Skal sammenlignes med '{other}', som ikke har en værdi.")
            return
        start, _, end = str(raw).partition(_DATE_RANGE_DELIMITER)
        compare_to = end if start_or_end == "end" else start
        if not compare_to:
            self.add(
                path, f"Skal sammenlignes med '{other}:{start_or_end}', som ikke har en værdi."
            )
            return
        other_day = _parse_day(compare_to)
        if other_day is None:
            return
        props = schema.get("properties") or {}
        title = (props.get(other) or {}).get("title") or other
        if kind == "minimum" and other_day > day:
            self.add(path, f"Datoen skal være samme dag som eller efter '{title}'.")
        elif kind == "maximum" and other_day < day:
            self.add(path, f"Datoen skal være samme dag som eller før '{title}'.")

    def _numeric_range(self, value: Any, required: bool, meta: dict, path: list) -> None:
        value = value if isinstance(value, dict) else {}
        low, high = value.get("min"), value.get("max")
        if required and (low is None or high is None):
            self.add(path, "Udfyld både minimum og maksimum.")
        minimum, maximum = meta.get("minimum"), meta.get("maximum")
        for name, number in (("min", low), ("max", high)):
            if number is None:
                continue
            if not re.match(r"^[0-9,.]*$", str(number)):
                self.add(path, "Skal være gyldige tal.")
                continue
            if not isinstance(number, int | float):
                continue
            if minimum is not None and number < minimum:
                self.add(path, f"{name} skal være mindst {minimum}.")
            if maximum is not None and number > maximum:
                self.add(path, f"{name} må højst være {maximum}.")
        if isinstance(low, int | float) and isinstance(high, int | float) and low > high:
            self.add(path, "min må ikke være større end max.")


# --- Offentlig API -------------------------------------------------------------------


def today_in_denmark() -> str:
    return datetime.now(_COPENHAGEN).date().isoformat()


def validate_form(
    schema: dict[str, Any],
    ui_schema: dict[str, Any] | None,
    form_data: dict[str, Any] | None,
    *,
    extensions: bool = True,
    today: str | None = None,
) -> FormErrors:
    """Valider formulardata. Returnerer fejl pr. feltsti; tom ordbog = gyldig."""
    if not isinstance(schema, dict) or not schema:
        return {}
    data = _strip_empty(form_data or {}, schema)
    errors: FormErrors = {}
    replaced: set[tuple[str, str]] = set()
    validator = _Validator(schema, format_checker=_format_checker)
    for error in _flatten(validator.iter_errors(data)):
        custom = _error_message_for(schema, error)
        if custom is not None:
            message, instance_path = custom
            key = _path_key(instance_path)
            if (key, message) not in replaced:
                replaced.add((key, message))
                errors.setdefault(key, []).append(FieldError("errorMessage", message))
            continue
        path = list(error.absolute_path)
        if error.validator == "required":
            prop = _missing_property(error)
            if prop is not None:
                path = path + [prop]
        errors.setdefault(_path_key(path), []).append(
            FieldError(str(error.validator), _message(error))
        )
    if extensions:
        _SpiffExtensions(errors, today or today_in_denmark()).run(schema, ui_schema or {}, data, [])
    return errors


def to_error_schema(errors: FormErrors) -> dict[str, Any]:
    """Fejl pr. feltsti som RJSF's ErrorSchema: ``{"felt": {"__errors": [...]}}``."""
    result: dict[str, Any] = {}
    for key, items in errors.items():
        node = result
        if key != ROOT:
            for part in key.split("."):
                node = node.setdefault(part, {})
        messages = node.setdefault("__errors", [])
        for item in items:
            if item.message not in messages:
                messages.append(item.message)
    return result
