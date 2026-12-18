"""Notifikationer: regler, modtagere, udbakke, afsender, fristjob og admin-endpoints."""

from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models import (
    GroupMailbox,
    NotificationEvent,
    NotificationOutbox,
    NotificationRecipients,
    NotificationRule,
    OutboxStatus,
    ParticipantAccess,
    PrincipalType,
    Process,
    ProcessRun,
    ProcessRunParticipant,
    StepRunStatus,
)
from app.models.notifications import naive_utc_now
from app.services import notifications
from app.services.step_status import StepStatusService, TaskState


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATIONS_ENABLED", True)
    monkeypatch.setattr(settings, "WORKFLOW_APP_URL", "https://workflow.example/")
    monkeypatch.setattr(settings, "NOTIFY_EMAIL_DOMAIN", "example.org")
    monkeypatch.setattr(settings, "NOTIFY_REDIRECT_TO", None)
    monkeypatch.setattr(settings, "MAIL_SENDER", "noreply@example.org")


class FakeSmtp:
    sent: list = []
    fail: Exception | None = None

    def send_message(self, message):
        if FakeSmtp.fail:
            raise FakeSmtp.fail
        FakeSmtp.sent.append(message)

    def quit(self):
        pass


@pytest.fixture()
def smtp():
    FakeSmtp.sent = []
    FakeSmtp.fail = None
    return FakeSmtp


@pytest.fixture()
def flow(world, session):
    """En kørsel med sagsnummer, barnenavn og CPR i meta og en Spiff-task på hvert step."""
    for step, spec in zip(world.steps, ["t_anmodning", "t_godkend", None], strict=True):
        step.meta = {"spiff_task_spec": spec} if spec else None
        session.add(step)
    session.commit()
    run_id = world.run(
        "SAG-1",
        case="c1",
        meta={"case_number": "SBSYS-1", "navn": "Barn Barnesen", "cpr": "010101-0000"},
    )
    run = session.get(ProcessRun, run_id)
    run.spiff_instance_id = "77"
    run.meta = {**run.meta, "started_by": "az10001"}
    session.add(run)
    session.commit()
    return run


def _act(session, run, step_id, principal, kind=PrincipalType.USER, **kw):
    session.add(
        ProcessRunParticipant(
            run_id=run.id,
            principal_type=kind,
            principal=principal,
            step_id=step_id,
            access=kw.pop("access", ParticipantAccess.ACT),
            **kw,
        )
    )
    session.commit()


def _ready(session, run, task_id, spec):
    service = StepStatusService(session)
    service.apply_task(run, TaskState(task_id, spec, "UserTask", "READY"))
    session.commit()


def _outbox(session):
    session.expire_all()
    return session.exec(select(NotificationOutbox).order_by(NotificationOutbox.id)).all()


# --- Regler og modtagere ------------------------------------------------------------------


def test_new_process_gets_step_ready_to_assignees(session, world):
    rules = session.exec(
        select(NotificationRule).where(NotificationRule.process_id == world.process.id)
    ).all()
    assert [(r.event, r.recipients, r.step_id, r.enabled) for r in rules] == [
        (NotificationEvent.STEP_READY, NotificationRecipients.ASSIGNEES, None, True)
    ]


def test_assignees_are_active_act_participants_on_the_step(session, world, flow):
    step, other = world.steps[0].id, world.steps[1].id
    _act(session, flow, step, "az1")
    _act(session, flow, step, "grp-1", PrincipalType.GROUP)
    _act(session, flow, step, "az2", access=ParticipantAccess.VIEW)
    _act(session, flow, other, "az3")
    _act(session, flow, None, "az4")
    _act(session, flow, step, "az5", valid_to=naive_utc_now() - timedelta(days=1))
    assert notifications.assignees(session, flow.id, step) == [("user", "az1"), ("group", "grp-1")]


def test_nothing_is_written_when_notifications_are_off(session, world, flow, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATIONS_ENABLED", False)
    _act(session, flow, world.steps[0].id, "az1")
    _ready(session, flow, "a1", "t_anmodning")
    assert _outbox(session) == []


def test_step_ready_mail_has_link_and_no_personal_data(session, world, flow, enabled):
    _act(session, flow, world.steps[0].id, "az1")
    _ready(session, flow, "a1", "t_anmodning")
    [row] = _outbox(session)
    assert row.dedup_key.startswith(f"step_ready:{flow.id}:")
    assert row.subject == "Opgave klar: Anmodning (SBSYS-1)"
    assert f"https://workflow.example/?run={flow.id}" in row.body
    assert "Barn" not in row.body + row.subject and "010101" not in row.body


def test_unassigned_step_gives_no_mail(session, flow, enabled):
    _ready(session, flow, "a1", "t_anmodning")
    assert _outbox(session) == []


def test_rule_for_one_step_only(session, world, flow, enabled):
    rule = session.exec(
        select(NotificationRule).where(NotificationRule.process_id == world.process.id)
    ).one()
    rule.step_id = world.steps[1].id
    session.add(rule)
    session.commit()
    _act(session, flow, world.steps[0].id, "az1")
    _act(session, flow, world.steps[1].id, "az2")
    _ready(session, flow, "a1", "t_anmodning")
    _ready(session, flow, "g1", "t_godkend")
    assert [r.recipient for r in _outbox(session)] == ["az2"]


def test_run_completed_goes_to_the_run_starter(session, world, flow, enabled):
    session.add(
        NotificationRule(
            process_id=world.process.id,
            event=NotificationEvent.RUN_COMPLETED,
            recipients=NotificationRecipients.RUN_STARTER,
        )
    )
    session.commit()
    service = StepStatusService(session)
    for task_id, spec in [("a1", "t_anmodning"), ("g1", "t_godkend")]:
        service.apply_task(flow, TaskState(task_id, spec, "UserTask", "COMPLETED"))
    flow.steps[2].status = StepRunStatus.SUCCESS
    service.finish_run(flow, completed=True)
    session.commit()
    rows = _outbox(session)
    assert [(r.event.value, r.recipient) for r in rows] == [("run_completed", "az10001")]
    assert rows[0].subject == "Forløb afsluttet: Godkendelsesflow (SBSYS-1)"


def test_run_started_goes_to_assignees_whose_task_is_not_ready(session, world, flow, enabled):
    session.add(
        NotificationRule(
            process_id=world.process.id,
            event=NotificationEvent.RUN_STARTED,
            recipients=NotificationRecipients.ASSIGNEES,
        )
    )
    session.commit()
    _act(session, flow, world.steps[0].id, "az1")
    _act(session, flow, world.steps[1].id, "az2")
    _ready(session, flow, "a1", "t_anmodning")
    notifications.enqueue_run_started(session, session.get(ProcessRun, flow.id))
    session.commit()
    events = [(r.event.value, r.recipient) for r in _outbox(session)]
    assert events == [("step_ready", "az1"), ("run_started", "az2")]


# --- Fristjob ------------------------------------------------------------------------------


def test_deadline_job_due_soon_and_overdue_once_per_deadline(session, world, flow, enabled):
    session.add_all(
        [
            NotificationRule(
                process_id=world.process.id,
                event=NotificationEvent.DUE_SOON,
                recipients=NotificationRecipients.ASSIGNEES,
                offset_days=2,
            ),
            NotificationRule(
                process_id=world.process.id,
                event=NotificationEvent.OVERDUE,
                recipients=NotificationRecipients.ADDRESS,
                address="leder@example.org",
            ),
        ]
    )
    session.commit()
    _act(session, flow, world.steps[0].id, "az1")
    _act(session, flow, world.steps[1].id, "az2")
    today = date(2026, 12, 18)
    steps = sorted(flow.steps, key=lambda s: s.step_index)
    steps[0].status, steps[0].due_date = StepRunStatus.ACTION_REQUIRED, today + timedelta(days=2)
    steps[1].status, steps[1].due_date = StepRunStatus.ACTION_REQUIRED, today - timedelta(days=1)
    steps[2].status, steps[2].due_date = StepRunStatus.SUCCESS, today - timedelta(days=5)
    session.add_all(steps)
    session.commit()
    # Dagen før: step 2 har frist samme dag (due_soon); step 1 er tre dage væk.
    assert notifications.check_deadlines(session, today - timedelta(days=1)) == 1
    # I dag: step 1 er to dage væk, og step 2 er overskredet. Fuldførte steps tæller ikke.
    assert notifications.check_deadlines(session, today) == 2
    assert notifications.check_deadlines(session, today) == 0
    rows = _outbox(session)
    assert sorted((r.event.value, r.recipient) for r in rows) == [
        ("due_soon", "az1"),
        ("due_soon", "az2"),
        ("overdue", "leder@example.org"),
    ]
    due_soon = next(r for r in rows if r.recipient == "az1")
    assert due_soon.dedup_key.endswith(":2026-12-20")
    assert "20.12.2026" in due_soon.body


# --- Afsender ------------------------------------------------------------------------------


def _row(session, flow, kind="user", recipient="az1", key=None) -> NotificationOutbox:
    row = NotificationOutbox(
        dedup_key=key or f"test:{kind}:{recipient}",
        event=NotificationEvent.STEP_READY,
        run_id=flow.id,
        recipient_type=kind,
        recipient=recipient,
        subject="Emne",
        body="Tekst\n",
    )
    session.add(row)
    session.commit()
    return row


def test_sender_sends_and_resolves_addresses(session, flow, enabled, smtp):
    session.add(GroupMailbox(group_key="grp-1", email="grp@example.org"))
    session.commit()
    _row(session, flow, "user", "az1")
    _row(session, flow, "group", "grp-1")
    _row(session, flow, "group", "grp-x")
    _row(session, flow, "address", "fast@example.org")
    result = notifications.send_pending(session, smtp_factory=FakeSmtp)
    assert result == {"sent": 3, "failed": 1, "retry": 0}
    assert sorted(m["To"] for m in smtp.sent) == [
        "az1@example.org",
        "fast@example.org",
        "grp@example.org",
    ]
    assert smtp.sent[0]["From"] == "noreply@example.org"
    failed = next(r for r in _outbox(session) if r.status == OutboxStatus.FAILED)
    assert "grp-x" in failed.error and "postkasse" in failed.error
    assert notifications.send_pending(session, smtp_factory=FakeSmtp) == {
        "sent": 0,
        "failed": 0,
        "retry": 0,
    }


def test_person_without_mail_domain_fails(session, flow, enabled, smtp, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFY_EMAIL_DOMAIN", None)
    _row(session, flow)
    assert notifications.send_pending(session, smtp_factory=FakeSmtp)["failed"] == 1
    assert "NOTIFY_EMAIL_DOMAIN" in _outbox(session)[0].error
    assert smtp.sent == []


def test_redirect_sends_everything_to_one_address(session, flow, enabled, smtp, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFY_REDIRECT_TO", "test@example.org")
    _row(session, flow)
    notifications.send_pending(session, smtp_factory=FakeSmtp)
    [message] = smtp.sent
    assert message["To"] == "test@example.org"
    assert "az1@example.org" in message.get_content()
    assert _outbox(session)[0].email == "az1@example.org"


def test_smtp_errors_are_retried_with_growing_delay_then_fail(
    session, flow, enabled, smtp, monkeypatch
):
    monkeypatch.setattr(settings, "NOTIFY_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "NOTIFY_RETRY_BASE_SECONDS", 60)
    smtp.fail = OSError("SMTP nede")
    row = _row(session, flow)
    delays = []
    for _ in range(3):
        before = naive_utc_now()
        notifications.send_pending(session, smtp_factory=FakeSmtp)
        session.refresh(row)
        delays.append(round((row.next_attempt_at - before).total_seconds() / 60))
        row.next_attempt_at = datetime(2000, 1, 1)
        session.add(row)
        session.commit()
    session.refresh(row)
    assert delays[:2] == [1, 2]
    assert row.status == OutboxStatus.FAILED and row.attempts == 3
    assert "SMTP nede" in row.error


# --- Admin-endpoints -----------------------------------------------------------------------


def test_admin_rules_get_and_put(client, keys, world):
    admin = {"X-API-Key": keys["admin"]}
    url = f"/api/v2/admin/processes/{world.process.id}/notification-rules"
    assert [r["event"] for r in client.get(url, headers=admin).json()] == ["step_ready"]
    body = [
        {"event": "step_ready", "recipients": "assignees"},
        {"event": "due_soon", "recipients": "assignees", "offset_days": 3},
        {"event": "run_completed", "recipients": "address", "address": "af@example.org"},
        {"event": "overdue", "recipients": "run_starter", "step_id": world.steps[1].id},
    ]
    response = client.put(url, json=body, headers=admin)
    assert response.status_code == 200, response.text
    assert [(r["event"], r["recipients"]) for r in client.get(url, headers=admin).json()] == [
        ("step_ready", "assignees"),
        ("due_soon", "assignees"),
        ("run_completed", "address"),
        ("overdue", "run_starter"),
    ]
    assert client.get(url, headers={"X-API-Key": keys["user"]}).status_code == 403
    assert (
        client.get("/api/v2/admin/processes/9999/notification-rules", headers=admin).status_code
        == 404
    )


@pytest.mark.parametrize(
    "rule, text",
    [
        ({"event": "step_ready", "recipients": "case_worker"}, "case_worker"),
        ({"event": "step_ready", "recipients": "address"}, "address mangler"),
        ({"event": "overdue", "recipients": "assignees", "offset_days": 1}, "offset_days"),
        ({"event": "step_ready", "recipients": "assignees", "step_id": 9999}, "hører ikke"),
    ],
)
def test_admin_rules_are_validated(client, keys, world, rule, text):
    url = f"/api/v2/admin/processes/{world.process.id}/notification-rules"
    response = client.put(url, json=[rule], headers={"X-API-Key": keys["admin"]})
    assert response.status_code == 400 and text in response.json()["detail"]


def test_admin_outbox_and_resend(client, keys, session, flow, enabled, smtp, monkeypatch):
    monkeypatch.setattr(settings, "NOTIFY_EMAIL_DOMAIN", None)
    _row(session, flow, "user", "az1")
    _row(session, flow, "address", "ok@example.org")
    notifications.send_pending(session, smtp_factory=FakeSmtp)
    admin = {"X-API-Key": keys["admin"]}
    rows = client.get("/api/v2/admin/notifications", headers=admin).json()
    assert [(r["recipient"], r["status"]) for r in rows] == [
        ("ok@example.org", "sent"),
        ("az1", "failed"),
    ]
    failed = client.get("/api/v2/admin/notifications?status=failed", headers=admin).json()
    assert [r["recipient"] for r in failed] == ["az1"]
    sent_id, failed_id = rows[0]["id"], rows[1]["id"]
    assert (
        client.post(f"/api/v2/admin/notifications/{sent_id}/resend", headers=admin).status_code
        == 409
    )
    resent = client.post(f"/api/v2/admin/notifications/{failed_id}/resend", headers=admin)
    assert resent.json()["status"] == "pending" and resent.json()["attempts"] == 0
    monkeypatch.setattr(settings, "NOTIFY_EMAIL_DOMAIN", "example.org")
    assert notifications.send_pending(session, smtp_factory=FakeSmtp)["sent"] == 1


def test_admin_group_mailboxes(client, keys):
    admin = {"X-API-Key": keys["admin"]}
    row = {"group_key": "grp-1", "email": "grp@example.org", "name": "PUF"}
    assert client.put("/api/v2/admin/group-mailboxes", json=row, headers=admin).json() == row
    assert client.get("/api/v2/admin/group-mailboxes", headers=admin).json() == [row]
    bad = {**row, "email": "ingen-adresse"}
    assert client.put("/api/v2/admin/group-mailboxes", json=bad, headers=admin).status_code == 400
    assert client.delete("/api/v2/admin/group-mailboxes/grp-1", headers=admin).status_code == 204
    assert client.get("/api/v2/admin/group-mailboxes", headers=admin).json() == []


def test_process_created_through_v1_gets_the_default_rule(client, keys, session):
    response = client.post(
        "/api/v1/processes/", json={"name": "Ny proces"}, headers={"X-API-Key": keys["admin"]}
    )
    assert response.status_code in (200, 201), response.text
    process = session.exec(select(Process).where(Process.name == "Ny proces")).one()
    rules = session.exec(
        select(NotificationRule).where(NotificationRule.process_id == process.id)
    ).all()
    assert [r.event for r in rules] == [NotificationEvent.STEP_READY]


def test_daily_job_waits_until_the_danish_clock_time():
    from zoneinfo import ZoneInfo

    from app.services.background import seconds_until

    dk = ZoneInfo("Europe/Copenhagen")
    assert seconds_until("07:00", datetime(2026, 12, 18, 6, 30, tzinfo=dk)) == 1800
    assert seconds_until("07:00", datetime(2026, 12, 18, 7, 0, tzinfo=dk)) == 86400
