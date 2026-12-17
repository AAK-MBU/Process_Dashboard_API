"""Udfald på steps: defineres med ``ui:outcome`` i opgavens uiSchema og gemmes ved afsendelse."""

import pytest

from app.models import ProcessRun, ProcessStepRun, StepRunStatus
from app.services.outcome import outcome_from_form
from tests.test_v2_start_form import AF, PUF, SL, VALID, _act, _run, _start
from tests.test_v2_start_form import sprog as sprog  # noqa: F401 (fixture)

SCHEMA = {
    "properties": {
        "beslutning": {
            "title": "Beslutning",
            "oneOf": [{"const": "ja", "title": "Godkend"}, {"const": "nej", "title": "Afvis"}],
        },
        "kommentar": {"title": "Kommentar"},
    },
    "dependencies": {"beslutning": {"oneOf": [{"properties": {"f2": {"title": "F2-sagsnummer"}}}]}},
}
DEFINITION = {
    "field": "beslutning",
    "values": {"nej": {"label": "Afvist", "kind": "negative"}},
    "details": ["f2", "tom"],
}


def test_outcome_has_only_the_named_fields():
    data = {"beslutning": "nej", "kommentar": "Personlig tekst", "f2": "F2-9", "tom": ""}
    outcome = outcome_from_form(SCHEMA, {"ui:outcome": DEFINITION}, data, "az1")
    assert outcome["value"] == "nej"
    assert (outcome["label"], outcome["kind"], outcome["by"]) == ("Afvist", "negative", "az1")
    assert outcome["details"] == [{"label": "F2-sagsnummer", "value": "F2-9"}]
    assert "Personlig tekst" not in str(outcome)
    assert outcome["at"].endswith("Z")


def test_unlisted_value_uses_the_option_title():
    outcome = outcome_from_form(SCHEMA, {"ui:outcome": DEFINITION}, {"beslutning": "ja"}, "az1")
    assert (outcome["label"], outcome["kind"]) == ("Godkend", "neutral")


@pytest.mark.parametrize(
    "ui,data",
    [
        ({}, {"beslutning": "ja"}),
        ({"ui:outcome": DEFINITION}, {}),
        ({"ui:outcome": {"values": {}}}, {"beslutning": "ja"}),
        (
            {"ui:outcome": {"field": "beslutning", "values": {"ja": {"kind": "rød"}}}},
            {"beslutning": "ja"},
        ),
        ({"ui:outcome": "beslutning"}, {"beslutning": "ja"}),
    ],
)
def test_no_or_invalid_definition_gives_no_outcome(ui, data):
    assert outcome_from_form(SCHEMA, ui, data, "az1") is None


@pytest.mark.usefixtures("sprog")
def test_rejection_by_school_leader_is_shown_on_step_and_run(client, user):
    run_id = _start(client, user, VALID).json()["id"]
    _act(
        client,
        user,
        SL,
        run_id,
        0,
        {"beslutning_skoleleder": "afvist", "kommentar_skoleleder": "x"},
    )
    run = _run(client, user, AF, run_id)
    first = run["steps"][0]["outcome"]
    assert (first["value"], first["label"], first["kind"]) == ("afvist", "Afvist", "negative")
    assert first["by"] == SL and first["details"] == []
    assert run["steps"][1]["outcome"] is None
    assert run["status"] == "completed"
    assert run["outcome"]["label"] == "Afvist"


@pytest.mark.usefixtures("sprog")
def test_puf_approval_shows_f2_case_number(client, user):
    run_id = _start(client, user, VALID).json()["id"]
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "godkendt"})
    assert _run(client, user, AF, run_id)["outcome"] is None  # kørslen er ikke færdig
    _act(client, user, PUF, run_id, 1, {"beslutning_puf": "godkendt", "f2_sagsnummer": "F2-1"})
    run = _run(client, user, AF, run_id)
    puf = run["steps"][1]["outcome"]
    assert (puf["label"], puf["kind"], puf["by"]) == ("Godkendt", "positive", PUF)
    assert puf["details"] == [{"label": "F2-sagsnummer", "value": "F2-1"}]
    assert run["outcome"]["label"] == "Godkendt"


@pytest.mark.usefixtures("sprog")
def test_outcome_is_cleared_when_the_step_runs_again(client, user, session):
    run_id = _start(client, user, VALID).json()["id"]
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "godkendt"})
    run = session.get(ProcessRun, run_id)
    step = min(run.steps, key=lambda s: s.step_index)
    assert step.outcome["value"] == "godkendt"
    step.status = StepRunStatus.PENDING
    session.add(step)
    session.commit()
    assert session.get(ProcessStepRun, step.id).outcome is None


@pytest.mark.usefixtures("sprog")
def test_v1_does_not_show_the_outcome(client, keys, user):
    from tests.conftest import headers

    run_id = _start(client, user, VALID).json()["id"]
    _act(client, user, SL, run_id, 0, {"beslutning_skoleleder": "afvist"})
    response = client.get(f"/api/v1/runs/{run_id}", headers=headers(keys["admin"]))
    assert response.status_code == 200
    assert "outcome" not in str(response.json())
