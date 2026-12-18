"""Step-status fra Spiffs event stream og afstemning mod task-info."""

import asyncio
import json
import uuid

import pytest
from sqlmodel import select

from app.core.config import settings
from app.integrations.spiff_events import SpiffEventListener, SpiffEventStore
from app.models import (
    NotificationOutbox,
    ParticipantAccess,
    ProcessRun,
    ProcessRunParticipant,
    ProcessStepRun,
    SpiffEvent,
    StepRunStatus,
)
from app.models.enums import ProcessRunStatus
from app.services import spiff_sync
from app.services.step_status import StepStatusService, TaskState
from tests.seed_helpers import seed_v2_demo

EXECUTE = "/api/v2/actions/execute"


def event(
    instance: str,
    *,
    etype: str = "spiff.task",
    task_id: str | None = None,
    spec: str | None = None,
    state: str | None = None,
    task_type: str = "UserTask",
    message: str | None = None,
    changed: float | None = None,
    **extra,
) -> dict:
    data = {"process_instance_id": int(instance), "message": message, **extra}
    if etype == "spiff.task":
        data.update(
            task_id=task_id,
            task_spec=spec,
            task_type=task_type,
            state=state,
            message=message or f"State changed to {state}",
        )
        if changed is not None:
            data["last_state_change"] = str(changed)
    return {
        "version": "1.0",
        "type": etype,
        "id": str(uuid.uuid4()),
        "source": "spiff-test",
        "timestamp": 0,
        "data": data,
    }


@pytest.fixture()
def flow(client, user, session, spiff):
    """En kørsel af Godkendelsesflow uden Spiff-status: step-runs er nulstillet, så testene
    selv styrer status med hændelser."""
    seed_v2_demo.seed(session)
    client.put("/api/v2/cases/sbsys/261901", headers=user("az90001"))
    body = client.post(
        "/api/v2/cases/sbsys/261901/runs",
        json={"workflow": "godkendelsesflow"},
        headers=user("az90001"),
    ).json()
    run = session.get(ProcessRun, body["id"])
    for step_run in run.steps:
        step_run.status = StepRunStatus.PENDING
        step_run.spiff_task_guid = None
        session.add(step_run)
    session.commit()
    return run


def _steps(session, run_id: int) -> list[ProcessStepRun]:
    session.expire_all()
    run = session.get(ProcessRun, run_id)
    return sorted(
        (s for s in run.steps if s.deleted_at is None), key=lambda s: (s.step_index, s.id)
    )


def _statuses(session, run_id: int) -> list[str]:
    return [s.status.value for s in _steps(session, run_id)]


# --- Hændelse → status ------------------------------------------------------------------


def test_ready_event_marks_step_and_links_task(session, flow):
    inst = flow.spiff_instance_id
    assert spiff_sync.store_and_apply(
        event(inst, task_id="t-1", spec="task_anmodning", state="READY")
    )
    steps = _steps(session, flow.id)
    assert steps[0].status == StepRunStatus.ACTION_REQUIRED
    assert steps[0].spiff_task_guid == "t-1"
    assert session.get(ProcessRun, flow.id).status == ProcessRunStatus.RUNNING
    stored = session.exec(select(SpiffEvent)).all()
    assert len(stored) == 1 and stored[0].processed_at is not None and stored[0].error is None


def test_same_event_twice_is_stored_once(session, flow):
    e = event(flow.spiff_instance_id, task_id="t-1", spec="task_anmodning", state="READY")
    assert spiff_sync.store_and_apply(e) is True
    assert spiff_sync.store_and_apply(e) is False
    assert len(session.exec(select(SpiffEvent)).all()) == 1


def test_states_follow_the_mapping(session, flow):
    inst = flow.spiff_instance_id
    for state in ("FUTURE", "READY", "WAITING", "COMPLETED"):
        spiff_sync.store_and_apply(event(inst, task_id="t-1", spec="task_anmodning", state=state))
        if state == "FUTURE":
            assert _steps(session, flow.id)[0].status == StepRunStatus.PENDING
    spiff_sync.store_and_apply(event(inst, task_id="t-2", spec="task_skoleleder", state="READY"))
    spiff_sync.store_and_apply(event(inst, task_id="t-2", spec="task_skoleleder", state="ERROR"))
    assert _statuses(session, flow.id)[:2] == ["success", "failed"]
    assert _steps(session, flow.id)[1].failure["task_id"] == "t-2"
    assert session.get(ProcessRun, flow.id).status == ProcessRunStatus.FAILED


def test_script_task_ready_is_running_not_action_required(session, flow):
    spiff_sync.store_and_apply(
        event(
            flow.spiff_instance_id,
            task_id="s-1",
            spec="task_anmodning",
            state="READY",
            task_type="ScriptTask",
        )
    )
    assert _steps(session, flow.id)[0].status == StepRunStatus.RUNNING


def test_new_task_id_for_a_step_gives_a_new_step_run(session, flow):
    """Flowet vender tilbage til samme step: historikken bevares."""
    inst = flow.spiff_instance_id
    for task_id, state in [("a1", "READY"), ("a1", "COMPLETED"), ("a2", "READY")]:
        spiff_sync.store_and_apply(event(inst, task_id=task_id, spec="task_anmodning", state=state))
    anmodning = [s for s in _steps(session, flow.id) if s.step_index == 0]
    assert [(s.spiff_task_guid, s.status.value) for s in anmodning] == [
        ("a1", "success"),
        ("a2", "action_required"),
    ]


def test_known_task_id_ready_again_reuses_the_step_run(session, flow):
    """Genforsøg efter fejl: samme step-run, rerun_count tælles op, fejlen fjernes."""
    inst = flow.spiff_instance_id
    for state in ("READY", "ERROR", "READY"):
        spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state=state))
    anmodning = [s for s in _steps(session, flow.id) if s.step_index == 0]
    assert len(anmodning) == 1
    assert anmodning[0].status == StepRunStatus.ACTION_REQUIRED
    assert anmodning[0].rerun_count == 1
    assert anmodning[0].failure is None


def test_multi_instance_children_get_a_step_run_each(session, flow):
    inst = flow.spiff_instance_id
    for task_id in ("c1", "c2"):
        spiff_sync.store_and_apply(
            event(inst, task_id=task_id, spec="task_skoleleder [child]", state="READY")
        )
    skoleleder = [s for s in _steps(session, flow.id) if s.step_index == 1]
    assert {s.spiff_task_guid for s in skoleleder} == {"c1", "c2"}


def test_unmapped_tasks_are_ignored_but_errors_show_on_the_last_step(session, flow):
    inst = flow.spiff_instance_id
    spiff_sync.store_and_apply(event(inst, task_id="x", spec="StartEvent_1", state="COMPLETED"))
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="READY"))
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="COMPLETED"))
    spiff_sync.store_and_apply(
        event(inst, task_id="scr", spec="Task_send", state="ERROR", task_type="ScriptTask")
    )
    first = _steps(session, flow.id)[0]
    assert first.status == StepRunStatus.FAILED
    assert first.failure["task_spec"] == "Task_send"
    # Scripttasken køres igen og lykkes: steppet er fuldført igen.
    spiff_sync.store_and_apply(
        event(inst, task_id="scr", spec="Task_send", state="COMPLETED", task_type="ScriptTask")
    )
    assert _steps(session, flow.id)[0].status == StepRunStatus.SUCCESS


def test_stale_event_does_not_override_a_newer_one(session, flow):
    inst = flow.spiff_instance_id
    now = 1000.0
    spiff_sync.store_and_apply(
        event(inst, task_id="a1", spec="task_anmodning", state="COMPLETED", changed=now + 2)
    )
    spiff_sync.store_and_apply(
        event(inst, task_id="a1", spec="task_anmodning", state="READY", changed=now + 1)
    )
    assert _steps(session, flow.id)[0].status == StepRunStatus.SUCCESS


def test_workflow_completed_finishes_the_run(session, flow):
    inst = flow.spiff_instance_id
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="READY"))
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="COMPLETED"))
    # En underproces' afslutning afslutter ikke kørslen.
    spiff_sync.store_and_apply(
        event(inst, etype="spiff.workflow", message="Workflow completed", parent_task_id="p")
    )
    assert _statuses(session, flow.id)[1] == "pending"
    spiff_sync.store_and_apply(event(inst, etype="spiff.workflow", message="Workflow completed"))
    assert _statuses(session, flow.id) == ["success", "optional", "optional", "pending", "pending"]


def test_workflow_cancelled_cancels_the_run(session, flow):
    inst = flow.spiff_instance_id
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="READY"))
    spiff_sync.store_and_apply(event(inst, etype="spiff.workflow", message="Workflow cancelled"))
    assert _statuses(session, flow.id)[:3] == ["cancelled", "optional", "optional"]
    assert session.get(ProcessRun, flow.id).status == ProcessRunStatus.CANCELLED


def test_unknown_instance_is_stored_without_error(session, flow):
    spiff_sync.store_and_apply(event("999999", task_id="z", spec="task_anmodning", state="READY"))
    row = session.exec(select(SpiffEvent)).one()
    assert row.processed_at is not None and row.error is None


def test_event_that_cannot_be_applied_is_stored_with_the_error(session, flow, monkeypatch):
    def boom(self, row):
        raise RuntimeError("kaput")

    monkeypatch.setattr(StepStatusService, "apply_event", boom)
    e = event(flow.spiff_instance_id, task_id="a1", spec="task_anmodning", state="READY")
    assert spiff_sync.store_and_apply(e)
    row = session.exec(select(SpiffEvent)).one()
    assert row.processed_at is None and "kaput" in row.error
    assert _steps(session, flow.id)[0].status == StepRunStatus.PENDING


def test_mark_ready_twice_gives_one_status_and_one_mail(session, flow, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATIONS_ENABLED", True)
    session.add(
        ProcessRunParticipant(
            run_id=flow.id,
            principal="az90001",
            step_id=_steps(session, flow.id)[0].step_id,
            access=ParticipantAccess.ACT,
        )
    )
    session.commit()
    inst = flow.spiff_instance_id
    for _ in range(2):
        spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="READY"))
    # Fejl og genforsøg på samme task giver heller ingen ny mail.
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="ERROR"))
    spiff_sync.store_and_apply(event(inst, task_id="a1", spec="task_anmodning", state="READY"))
    rows = session.exec(select(NotificationOutbox)).all()
    assert [(r.event.value, r.recipient) for r in rows] == [("step_ready", "az90001")]


def test_status_change_and_outbox_roll_back_together(session, flow, monkeypatch):
    """Fejler behandlingen efter statusændringen, gemmes hverken status eller besked."""
    monkeypatch.setattr(settings, "NOTIFICATIONS_ENABLED", True)
    session.add(
        ProcessRunParticipant(
            run_id=flow.id,
            principal="az90001",
            step_id=_steps(session, flow.id)[0].step_id,
            access=ParticipantAccess.ACT,
        )
    )
    session.commit()
    original = StepStatusService.apply_event

    def apply_then_fail(self, row):
        original(self, row)
        self.db.flush()
        raise RuntimeError("efter status")

    monkeypatch.setattr(StepStatusService, "apply_event", apply_then_fail)
    spiff_sync.store_and_apply(
        event(flow.spiff_instance_id, task_id="a1", spec="task_anmodning", state="READY")
    )
    assert _steps(session, flow.id)[0].status == StepRunStatus.PENDING
    assert session.exec(select(NotificationOutbox)).all() == []


# --- Lytteren: kvittering først efter lagring ----------------------------------------------


async def _talk(listener: SpiffEventListener, lines: list[bytes]) -> list[bytes]:
    await listener.start()
    port = listener._server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"SPIFF-ANALYTICS/2\n")
    await writer.drain()
    replies = [await reader.readline()]
    for line in lines:
        writer.write(line + b"\n")
        await writer.drain()
        replies.append(await asyncio.wait_for(reader.readline(), 5))
    writer.close()
    await listener.stop()
    return replies


def test_listener_acks_only_after_the_event_is_stored(client, session, flow):
    seen = []

    def handler(e):
        spiff_sync.store_and_apply(e)
        with spiff_sync.Session(spiff_sync.engine) as db:
            seen.append(db.get(SpiffEvent, e["id"]) is not None)

    e = event(flow.spiff_instance_id, task_id="a1", spec="task_anmodning", state="READY")
    listener = SpiffEventListener("127.0.0.1", 0, SpiffEventStore(), handler=handler)
    replies = asyncio.run(_talk(listener, [json.dumps(e).encode()]))
    assert replies == [b"READY\n", f"ACK {e['id']}\n".encode()]
    assert seen == [True]
    assert _steps(session, flow.id)[0].status == StepRunStatus.ACTION_REQUIRED


def test_listener_does_not_ack_when_storing_fails():
    def handler(e):
        raise OSError("database nede")

    store = SpiffEventStore()
    e = event("1", task_id="a1", spec="task_anmodning", state="READY")
    listener = SpiffEventListener("127.0.0.1", 0, store, handler=handler)
    replies = asyncio.run(_talk(listener, [json.dumps(e).encode()]))
    assert replies == [b"READY\n", b""]  # forbindelsen lukkes uden ACK
    assert store.stats.events_unstored == 1
    assert store.query() == []


def test_listener_nacks_invalid_lines():
    listener = SpiffEventListener("127.0.0.1", 0, SpiffEventStore(), handler=lambda e: None)
    replies = asyncio.run(_talk(listener, [b"not json", b'{"type": "spiff.task"}']))
    assert replies == [b"READY\n", b"NACK invalid json\n", b"NACK event has no id\n"]


# --- Afstemning mod task-info ---------------------------------------------------------------


def test_reconcile_links_the_ready_task(client, user, session, flow, spiff):
    """Uden hændelser finder afstemningen den klare task og kobler den til steppet."""
    spiff_sync.reconcile_run(session, spiff, flow.id)
    steps = _steps(session, flow.id)
    assert steps[0].status == StepRunStatus.ACTION_REQUIRED and steps[0].spiff_task_guid


def test_reconcile_catches_tasks_solved_elsewhere(client, user, session, flow, spiff):
    """En task løst uden om API'et (fx i Spiffs UI) fanges af afstemningsjobbet."""
    spiff_sync.reconcile_run(session, spiff, flow.id)
    model = "procesoverblik/godkendelsesflow"
    task = spiff.list_ready_tasks(model, flow.spiff_instance_id)[0]
    spiff.put_task(flow.spiff_instance_id, task.guid, {"anmodningstype": "Skoleskift"})
    assert flow.id in spiff_sync.open_run_ids(session, 100)
    result = spiff_sync.reconcile_open_runs(spiff)
    assert result["errors"] == 0 and result["changed"] >= 2
    assert _statuses(session, flow.id)[:2] == ["success", "action_required"]
    # Afstemningen er idempotent.
    assert spiff_sync.reconcile_run(session, spiff, flow.id) == 0


def test_reconcile_finishes_terminated_and_completed_instances(client, session, flow, spiff):
    spiff_sync.reconcile_run(session, spiff, flow.id)
    spiff._http.post(f"http://mock-spiff/mock/process-instances/{flow.spiff_instance_id}/terminate")
    spiff_sync.reconcile_run(session, spiff, flow.id)
    assert _statuses(session, flow.id)[:3] == ["cancelled", "optional", "optional"]
    assert session.get(ProcessRun, flow.id).status == ProcessRunStatus.CANCELLED
    assert flow.id not in spiff_sync.open_run_ids(session, 100)


def test_open_task_already_solved_in_spiff_reconciles(client, user, session, spiff):
    seed_v2_demo.seed(session)
    client.put("/api/v2/cases/sbsys/261901", headers=user("az90001"))
    run = client.post(
        "/api/v2/cases/sbsys/261901/runs",
        json={"workflow": "godkendelsesflow"},
        headers=user("az90001"),
    ).json()
    ref = run["steps"][0]["action_element"]["actions"][0]["ref"]
    instance = session.get(ProcessRun, run["id"]).spiff_instance_id
    task = spiff.list_ready_tasks("procesoverblik/godkendelsesflow", instance)[0]
    spiff.put_task(instance, task.guid, {"anmodningstype": "Skoleskift"})
    response = client.post(EXECUTE, json={"ref": ref}, headers=user("az90001"))
    assert response.status_code == 409
    assert _statuses(session, run["id"])[:2] == ["success", "action_required"]


def test_admin_reconcile_endpoint(client, keys, session, flow, spiff):
    response = client.post(
        f"/api/v2/admin/runs/{flow.id}/reconcile", headers={"X-API-Key": keys["admin"]}
    )
    assert response.status_code == 200 and response.json()["changed"] >= 1
    assert (
        client.post(
            f"/api/v2/admin/runs/{flow.id}/reconcile", headers={"X-API-Key": keys["user"]}
        ).status_code
        == 403
    )


def test_run_status_counts_steps_the_event_did_not_touch(session, flow):
    """Kørslens status beregnes ud fra alle step-runs, også dem hændelsen ikke ændrer."""
    steps = _steps(session, flow.id)
    steps[0].status, steps[0].spiff_task_guid = StepRunStatus.SUCCESS, "a1"
    steps[2].status, steps[2].spiff_task_guid = StepRunStatus.ACTION_REQUIRED, "f1"
    session.add_all(steps)
    session.commit()
    spiff_sync.store_and_apply(
        event(flow.spiff_instance_id, task_id="s1", spec="task_skoleleder", state="COMPLETED")
    )
    session.expire_all()
    assert session.get(ProcessRun, flow.id).status == ProcessRunStatus.RUNNING


def test_event_older_than_the_reconciled_state_is_ignored(session, flow):
    """En hændelse, Spiff sender sent (fx efter en pause), ruller ikke afstemningen tilbage:
    task-info's ``last_state_change`` gemmes på step-runnet og ordner hændelserne."""
    run = session.get(ProcessRun, flow.id)
    service = StepStatusService(session)
    service.apply_task(run, TaskState("a1", "task_anmodning", "UserTask", "COMPLETED", None, 500.0))
    session.commit()
    del service
    assert _steps(session, flow.id)[0].spiff_last_state_change == 500.0
    inst = flow.spiff_instance_id
    spiff_sync.store_and_apply(
        event(inst, task_id="a1", spec="task_anmodning", state="READY", changed=400.0)
    )
    assert _steps(session, flow.id)[0].status == StepRunStatus.SUCCESS
    # En nyere tilstand (genforsøg) gælder.
    spiff_sync.store_and_apply(
        event(inst, task_id="a1", spec="task_anmodning", state="READY", changed=600.0)
    )
    assert _steps(session, flow.id)[0].status == StepRunStatus.ACTION_REQUIRED


def test_fast_ready_then_error_is_applied_in_order(session, flow):
    """READY og ERROR inden for samme millisekund: begge anvendes."""
    inst = flow.spiff_instance_id
    for state, changed in (("READY", 1000.001), ("ERROR", 1000.002)):
        spiff_sync.store_and_apply(
            event(
                inst,
                task_id="k1",
                spec="task_skoleleder",
                state=state,
                task_type="ScriptTask",
                changed=changed,
            )
        )
    assert _steps(session, flow.id)[1].status == StepRunStatus.FAILED
