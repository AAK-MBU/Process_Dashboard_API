"""Procesmodeller i mock-Spiff: menneskelige tasks med danske formularer (RJSF-skemaer).

BPMN-id'erne (``id``) skal matche ``process_step.meta.spiff_task_spec`` i API'ets seed.
"""

GODKENDELSESFLOW = "procesoverblik/godkendelsesflow"
SPROG_PLUS = "procesoverblik/sprog-plus"

# Beskeder, der starter modellerne med data (message start events).
START_GODKENDELSESFLOW = "procesoverblik/start-godkendelsesflow"
START_SPROG_PLUS = "procesoverblik/start-sprog-plus"

_BESLUTNING = {
    "type": "string",
    "title": "Beslutning",
    "enum": ["Godkendt", "Afvist", "Sendt retur"],
}

MODELS: dict[str, list[dict]] = {
    GODKENDELSESFLOW: [
        {
            "id": "task_anmodning",
            "title": "Beskriv anmodningen",
            "schema": {
                "type": "object",
                "required": ["anmodningstype", "begrundelse"],
                "properties": {
                    "anmodningstype": {
                        "type": "string",
                        "title": "Hvad drejer anmodningen sig om?",
                        "enum": ["Skoleskift", "Fritagelse for undervisning", "Udvidet SFO-tid"],
                    },
                    "begrundelse": {"type": "string", "title": "Begrundelse", "minLength": 1},
                    "oensket_startdato": {
                        "type": "string",
                        "format": "date",
                        "title": "Ønsket startdato",
                    },
                    "foraeldre_samtykke": {
                        "type": "boolean",
                        "title": "Forældremyndighedsindehaverne har givet samtykke",
                        "default": False,
                    },
                },
            },
            "ui_schema": {
                "ui:order": [
                    "anmodningstype",
                    "begrundelse",
                    "oensket_startdato",
                    "foraeldre_samtykke",
                ],
                "begrundelse": {"ui:widget": "textarea", "ui:options": {"rows": 4}},
                "oensket_startdato": {"ui:widget": "date"},
            },
        },
        {
            "id": "task_skoleleder",
            "title": "Skolelederens godkendelse",
            "schema": {
                "type": "object",
                "required": ["beslutning"],
                "properties": {
                    "beslutning": _BESLUTNING,
                    "bemaerkning": {"type": "string", "title": "Bemærkning til forvaltningen"},
                },
            },
            "ui_schema": {
                "beslutning": {"ui:widget": "radio"},
                "bemaerkning": {"ui:widget": "textarea"},
            },
        },
        {
            "id": "task_forvaltning",
            "title": "Forvaltningens godkendelse",
            "schema": {
                "type": "object",
                "required": ["beslutning"],
                "properties": {
                    "beslutning": _BESLUTNING,
                    "svarfrist": {"type": "string", "format": "date", "title": "Svarfrist"},
                    "note": {"type": "string", "title": "Intern note"},
                },
            },
            "ui_schema": {
                "beslutning": {"ui:widget": "radio"},
                "svarfrist": {"ui:widget": "date"},
                "note": {"ui:widget": "textarea"},
            },
        },
    ],
    SPROG_PLUS: [
        {
            "id": "task_henvisning",
            "title": "Registrér henvisning",
            "schema": {
                "type": "object",
                "required": ["henvisningsaarsag"],
                "properties": {
                    "henvisningsaarsag": {
                        "type": "string",
                        "title": "Årsag til henvisning",
                        "enum": [
                            "Sprogvurdering ved skolestart",
                            "Bekymring fra dagtilbud",
                            "Tilflytter",
                        ],
                    },
                    "henvist_af": {
                        "type": "string",
                        "title": "Henvist af",
                        "enum": ["Skole", "Dagtilbud", "Forældre"],
                    },
                    "modersmaal": {"type": "string", "title": "Modersmål"},
                },
            },
            "ui_schema": {"henvist_af": {"ui:widget": "radio"}},
        },
        {
            "id": "task_sprogvurdering",
            "title": "Sprogvurdering",
            "schema": {
                "type": "object",
                "required": ["vurdering"],
                "properties": {
                    "vurdering": {
                        "type": "string",
                        "title": "Resultat",
                        "enum": ["Generel indsats", "Fokuseret indsats", "Særlig indsats"],
                    },
                    "testdato": {"type": "string", "format": "date", "title": "Testdato"},
                    "observationer": {"type": "string", "title": "Observationer"},
                },
            },
            "ui_schema": {
                "vurdering": {"ui:widget": "radio"},
                "testdato": {"ui:widget": "date"},
                "observationer": {"ui:widget": "textarea", "ui:options": {"rows": 5}},
            },
        },
        {
            "id": "task_tilbud",
            "title": "Opret tilbud",
            "schema": {
                "type": "object",
                "required": ["tilbudstype"],
                "properties": {
                    "tilbudstype": {
                        "type": "string",
                        "title": "Tilbud",
                        "enum": ["Sprogstøtte i klassen", "Holdundervisning", "Modtageklasse"],
                    },
                    "startdato": {"type": "string", "format": "date", "title": "Startdato"},
                    "timer_pr_uge": {
                        "type": "integer",
                        "title": "Timer pr. uge",
                        "minimum": 1,
                        "maximum": 20,
                    },
                    "foraeldre_informeret": {
                        "type": "boolean",
                        "title": "Forældrene er informeret",
                        "default": False,
                    },
                },
            },
            "ui_schema": {"startdato": {"ui:widget": "date"}},
        },
    ],
}

MESSAGES = {START_GODKENDELSESFLOW: GODKENDELSESFLOW, START_SPROG_PLUS: SPROG_PLUS}

# Gyldige svar pr. task, som seedet bruger til at spole demo-instanser frem.
SAMPLE_ANSWERS: dict[str, dict] = {
    "task_anmodning": {"anmodningstype": "Skoleskift", "begrundelse": "Familien flytter."},
    "task_skoleleder": {"beslutning": "Godkendt"},
    "task_forvaltning": {"beslutning": "Godkendt"},
    "task_henvisning": {"henvisningsaarsag": "Tilflytter", "henvist_af": "Skole"},
    "task_sprogvurdering": {"vurdering": "Fokuseret indsats"},
    "task_tilbud": {"tilbudstype": "Holdundervisning", "timer_pr_uge": 4},
}
