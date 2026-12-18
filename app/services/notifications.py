"""Notifikationer i API v2: regler, udbakke, afsender og fristjob.

En hændelse (``step_ready``, ``run_started``, ``due_soon``, ``overdue``,
``run_completed``) slår processens aktive regler op i ``notification_rule`` og skriver
én række pr. modtager i ``notification_outbox`` i kalderens transaktion. Rækken har en
unik ``dedup_key`` (hændelse, kørsel, step-run, modtager og ved frister fristdatoen), så
samme besked kun oprettes én gang. Er ``NOTIFICATIONS_ENABLED`` falsk, skrives intet.

Modtagere:

- ``assignees``: aktive deltagere med ``act`` på netop steppet (som filtret ``my_tasks``).
- ``run_starter``: ``process_run.meta["started_by"]``.
- ``address``: reglens faste adresse.
- ``case_worker`` understøttes ikke endnu og giver ingen modtagere.

Afsenderen (``send_pending``) sender ventende rækker med ``smtplib``. En person slås op
med ``resolve_user_email`` (``<ident>@NOTIFY_EMAIL_DOMAIN``), en gruppe i
``group_mailbox``. Kan adressen ikke findes, bliver rækken ``failed`` med det samme. Fejler
SMTP, prøves igen med stigende ventetid (``NOTIFY_RETRY_BASE_SECONDS`` · 2^(forsøg−1)),
indtil ``NOTIFY_MAX_ATTEMPTS`` er nået. ``NOTIFY_REDIRECT_TO`` sender alle mails til én
adresse og skriver den egentlige modtager øverst i brødteksten.

Mails indeholder højst proces, step, sagsnummer, frist og et link til forløbet i portalen
(``<WORKFLOW_APP_URL>/?run=<id>``), aldrig CPR eller barnets navn.
"""

import logging
import smtplib
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from sqlalchemy import or_, update
from sqlmodel import Session, select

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
    ProcessRun,
    ProcessRunParticipant,
    ProcessStepRun,
    RecipientType,
)
from app.models.notifications import naive_utc_now
from app.services.v2_runs import WAITING, live_steps

logger = logging.getLogger(__name__)

_SUBJECTS = {
    NotificationEvent.STEP_READY: "Opgave klar: {step}",
    NotificationEvent.RUN_STARTED: "Forløb startet: {process}",
    NotificationEvent.DUE_SOON: "Frist nærmer sig: {step}",
    NotificationEvent.OVERDUE: "Frist overskredet: {step}",
    NotificationEvent.RUN_COMPLETED: "Forløb afsluttet: {process}",
}

_BODIES = {
    NotificationEvent.STEP_READY: "Du har en opgave, der venter: {step} i {process}.",
    NotificationEvent.RUN_STARTED: "Et forløb er startet: {process}. Du får en opgave i det.",
    NotificationEvent.DUE_SOON: "Fristen for {step} i {process} er {due_date}.",
    NotificationEvent.OVERDUE: "Fristen for {step} i {process} var {due_date} og er overskredet.",
    NotificationEvent.RUN_COMPLETED: "Forløbet {process} er afsluttet.",
}


class _SafeDict(dict):
    """Ukendte felter i en skabelon bliver stående som ``{felt}``."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def run_link(run_id: int) -> str:
    """Link til forløbet i portalen."""
    base = (settings.WORKFLOW_APP_URL or "").rstrip("/")
    return f"{base}/?run={run_id}"


def _fields(run: ProcessRun, step_run: ProcessStepRun | None, due: date | None) -> dict[str, str]:
    """Skabelonfelterne. Kun proces, step, sagsnummer, frist og link (ingen personoplysninger)."""
    return {
        "process": run.process.name if run.process else "forløb",
        "step": step_run.step.name if step_run and step_run.step else "",
        "case_number": str((run.meta or {}).get("case_number") or ""),
        "due_date": due.strftime("%d.%m.%Y") if due else "",
        "link": run_link(run.id),
    }


def render(
    event: NotificationEvent,
    run: ProcessRun,
    step_run: ProcessStepRun | None,
    template: str | None = None,
    due: date | None = None,
) -> tuple[str, str]:
    """(emne, brødtekst) for beskeden.

    Args:
        event: Hændelsen.
        run: Kørslen; læser ``process.name``, ``meta.case_number`` og ``id``.
        step_run: Step-runnet, hvis hændelsen gælder et step.
        template: Reglens brødtekst, eller None for standardteksten.
        due: Fristen ved ``due_soon``/``overdue``.
    """
    fields = _SafeDict(_fields(run, step_run, due))
    subject = _SUBJECTS[event].format_map(fields)
    if fields["case_number"]:
        subject += f" ({fields['case_number']})"
    text = (template or _BODIES[event]).format_map(fields)
    lines = [text, ""]
    if fields["case_number"]:
        lines.append(f"Sagsnummer: {fields['case_number']}")
    if fields["due_date"] and "{due_date}" not in (template or _BODIES[event]):
        lines.append(f"Frist: {fields['due_date']}")
    lines.append(f"Se forløbet: {fields['link']}")
    return subject[:255], "\n".join(lines) + "\n"


# --- Modtagere -------------------------------------------------------------------------


def _active_act_participants(db: Session, run_id: int, step_id: int) -> list[tuple[str, str]]:
    """(principaltype, principal) for aktive deltagere med ``act`` på steppet."""
    now = naive_utc_now()
    rows = db.exec(
        select(ProcessRunParticipant.principal_type, ProcessRunParticipant.principal).where(
            ProcessRunParticipant.run_id == run_id,
            ProcessRunParticipant.step_id == step_id,
            ProcessRunParticipant.access == ParticipantAccess.ACT,
            or_(
                ProcessRunParticipant.valid_from.is_(None), ProcessRunParticipant.valid_from <= now
            ),
            or_(ProcessRunParticipant.valid_to.is_(None), ProcessRunParticipant.valid_to > now),
        )
    ).all()
    result = []
    for principal_type, principal in rows:
        kind = RecipientType.GROUP if principal_type == PrincipalType.GROUP else RecipientType.USER
        result.append((kind, principal))
    return result


def assignees(db: Session, run_id: int, step_id: int | None) -> list[tuple[str, str]]:
    """Modtagerne ``assignees`` for et step: samme deltagere som filtret ``my_tasks``.

    Returns:
        (``RecipientType``, az-ident eller gruppenøgle), uden dubletter.
    """
    if step_id is None:
        return []
    return list(dict.fromkeys(_active_act_participants(db, run_id, step_id)))


def _recipients(
    db: Session, rule: NotificationRule, run: ProcessRun, step_ids: Iterable[int | None]
) -> list[tuple[str, str]]:
    if rule.recipients == NotificationRecipients.ASSIGNEES:
        found: list[tuple[str, str]] = []
        for step_id in step_ids:
            found.extend(assignees(db, run.id, step_id))
        return list(dict.fromkeys(found))
    if rule.recipients == NotificationRecipients.RUN_STARTER:
        starter = (run.meta or {}).get("started_by")
        return [(RecipientType.USER, str(starter))] if starter else []
    if rule.recipients == NotificationRecipients.ADDRESS and rule.address:
        return [(RecipientType.ADDRESS, rule.address)]
    return []


# --- Udbakke -----------------------------------------------------------------------------


def _rules(db: Session, process_id: int | None, event: NotificationEvent) -> list[NotificationRule]:
    if process_id is None:
        return []
    return list(
        db.exec(
            select(NotificationRule)
            .where(
                NotificationRule.process_id == process_id,
                NotificationRule.event == event,
                NotificationRule.enabled.is_(True),
            )
            .order_by(NotificationRule.id)
        ).all()
    )


def _exists(db: Session, key: str) -> bool:
    for obj in db.new:
        if isinstance(obj, NotificationOutbox) and obj.dedup_key == key:
            return True
    return (
        db.exec(select(NotificationOutbox.id).where(NotificationOutbox.dedup_key == key)).first()
        is not None
    )


def _add(
    db: Session,
    *,
    event: NotificationEvent,
    rule: NotificationRule,
    run: ProcessRun,
    step_run: ProcessStepRun | None,
    recipient: tuple[str, str],
    due: date | None = None,
) -> NotificationOutbox | None:
    kind, value = recipient
    parts = [event.value, str(run.id), str(step_run.id if step_run else "-"), kind.value, value]
    if due is not None:
        parts.append(due.isoformat())
    key = ":".join(parts)[:400]
    if _exists(db, key):
        return None
    subject, body = render(event, run, step_run, rule.template, due)
    row = NotificationOutbox(
        dedup_key=key,
        event=event,
        rule_id=rule.id,
        run_id=run.id,
        step_run_id=step_run.id if step_run else None,
        recipient_type=kind,
        recipient=value,
        subject=subject,
        body=body,
    )
    db.add(row)
    return row


def _step_rules(rules: list[NotificationRule], step_id: int | None) -> list[NotificationRule]:
    return [r for r in rules if r.step_id is None or r.step_id == step_id]


def enqueue_step_event(
    db: Session,
    event: NotificationEvent,
    run: ProcessRun,
    step_run: ProcessStepRun,
    due: date | None = None,
) -> int:
    """Skriv beskeder for en hændelse på ét step-run (fx ``step_ready``) i kalderens
    transaktion.

    Returns:
        Antal nye rækker i udbakken.
    """
    if not settings.NOTIFICATIONS_ENABLED:
        return 0
    if step_run.id is None:
        db.flush()
    count = 0
    for rule in _step_rules(_rules(db, run.process_id, event), step_run.step_id):
        for recipient in _recipients(db, rule, run, [step_run.step_id]):
            if _add(
                db, event=event, rule=rule, run=run, step_run=step_run, recipient=recipient, due=due
            ):
                count += 1
    return count


def enqueue_run_started(db: Session, run: ProcessRun) -> int:
    """``run_started``: deltagere på steps, hvis opgave endnu ikke er klar, og evt. den, der
    startede forløbet. Én besked pr. modtager pr. kørsel."""
    if not settings.NOTIFICATIONS_ENABLED:
        return 0
    steps = live_steps(run)
    not_ready = [s.step_id for s in steps if s.status not in WAITING]
    count = 0
    for rule in _rules(db, run.process_id, NotificationEvent.RUN_STARTED):
        step_ids = [sid for sid in not_ready if rule.step_id is None or rule.step_id == sid]
        for recipient in _recipients(db, rule, run, step_ids):
            if _add(
                db,
                event=NotificationEvent.RUN_STARTED,
                rule=rule,
                run=run,
                step_run=None,
                recipient=recipient,
            ):
                count += 1
    return count


def enqueue_run_completed(db: Session, run: ProcessRun) -> int:
    """``run_completed``: Spiff har meldt flowet afsluttet."""
    if not settings.NOTIFICATIONS_ENABLED:
        return 0
    steps = [s.step_id for s in live_steps(run)]
    count = 0
    for rule in _rules(db, run.process_id, NotificationEvent.RUN_COMPLETED):
        step_ids = [sid for sid in steps if rule.step_id is None or rule.step_id == sid]
        for recipient in _recipients(db, rule, run, step_ids):
            if _add(
                db,
                event=NotificationEvent.RUN_COMPLETED,
                rule=rule,
                run=run,
                step_run=None,
                recipient=recipient,
            ):
                count += 1
    return count


# --- Fristjob ----------------------------------------------------------------------------


def _today() -> date:
    from app.services.v2_runs import danish_today

    return danish_today()


def check_deadlines(db: Session, today: date | None = None) -> int:
    """Skriv ``due_soon`` og ``overdue`` for ventende steps med frist (dansk dato).

    ``due_soon`` sendes, når der er højst ``offset_days`` dage til fristen (standard 1), og
    ``overdue``, når fristen er overskredet. Fristdatoen indgår i ``dedup_key``, så hver
    frist kun giver én besked pr. modtager. Committer selv.

    Returns:
        Antal nye rækker i udbakken.
    """
    if not settings.NOTIFICATIONS_ENABLED:
        return 0
    today = today or _today()
    events = (NotificationEvent.DUE_SOON, NotificationEvent.OVERDUE)
    process_ids = db.exec(
        select(NotificationRule.process_id)
        .where(NotificationRule.event.in_(events), NotificationRule.enabled.is_(True))
        .distinct()
    ).all()
    if not process_ids:
        return 0
    max_offset = max(
        [
            r.offset_days or 1
            for r in db.exec(
                select(NotificationRule).where(NotificationRule.event == NotificationEvent.DUE_SOON)
            ).all()
        ]
        or [1]
    )
    rows = db.exec(
        select(ProcessStepRun, ProcessRun)
        .join(ProcessRun, ProcessRun.id == ProcessStepRun.run_id)
        .where(
            ProcessRun.process_id.in_(process_ids),
            ProcessRun.deleted_at.is_(None),
            ProcessStepRun.deleted_at.is_(None),
            ProcessStepRun.status.in_(WAITING),
            ProcessStepRun.due_date.is_not(None),
            ProcessStepRun.due_date <= today + timedelta(days=max_offset),
        )
    ).all()
    count = 0
    for step_run, run in rows:
        due = step_run.due_date
        if due < today:
            event = NotificationEvent.OVERDUE
        else:
            event = NotificationEvent.DUE_SOON
        for rule in _step_rules(_rules(db, run.process_id, event), step_run.step_id):
            if event == NotificationEvent.DUE_SOON:
                offset = rule.offset_days if rule.offset_days is not None else 1
                if (due - today).days > offset:
                    continue
            for recipient in _recipients(db, rule, run, [step_run.step_id]):
                if _add(
                    db,
                    event=event,
                    rule=rule,
                    run=run,
                    step_run=step_run,
                    recipient=recipient,
                    due=due,
                ):
                    count += 1
    db.commit()
    return count


# --- Afsender ----------------------------------------------------------------------------


def resolve_user_email(az_ident: str) -> str | None:
    """Mailadressen for et az-ident: ``<ident>@NOTIFY_EMAIL_DOMAIN``, eller None, når
    domænet ikke er sat."""
    domain = (settings.NOTIFY_EMAIL_DOMAIN or "").strip().lstrip("@")
    if not domain or not az_ident:
        return None
    return f"{az_ident}@{domain}"


def resolve_address(db: Session, row: NotificationOutbox) -> tuple[str | None, str | None]:
    """(adresse, fejltekst) for rækkens modtager."""
    if row.recipient_type == RecipientType.ADDRESS:
        return row.recipient, None
    if row.recipient_type == RecipientType.GROUP:
        mailbox = db.get(GroupMailbox, row.recipient)
        if mailbox is None or not mailbox.email:
            return None, f"Gruppen {row.recipient} har ingen postkasse i group_mailbox."
        return mailbox.email, None
    email = resolve_user_email(row.recipient)
    if email is None:
        return None, (
            f"Mailadressen for {row.recipient} kan ikke findes (NOTIFY_EMAIL_DOMAIN er ikke sat)."
        )
    return email, None


SmtpFactory = Callable[[], Any]


def _default_smtp() -> smtplib.SMTP:
    if not settings.SMTP_SERVER:
        raise RuntimeError("SMTP_SERVER er ikke sat")
    return smtplib.SMTP(settings.SMTP_SERVER, settings.SMTP_PORT, timeout=30)


def _message(row: NotificationOutbox, to: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = settings.MAIL_SENDER or "noreply@localhost"
    message["To"] = to
    message["Subject"] = row.subject
    body = row.body
    if settings.NOTIFY_REDIRECT_TO:
        body = f"[Omdirigeret. Modtager i drift: {row.email or row.recipient}]\n\n{body}"
    message.set_content(body)
    return message


def _claim(db: Session, row: NotificationOutbox, now: datetime) -> bool:
    """Lås rækken til denne afsender ved at flytte ``next_attempt_at`` frem (betinget
    UPDATE, så to afsendere ikke tager samme række)."""
    lease = now + timedelta(minutes=5)
    result = db.exec(
        update(NotificationOutbox)
        .where(
            NotificationOutbox.id == row.id,
            NotificationOutbox.status == OutboxStatus.PENDING,
            NotificationOutbox.next_attempt_at == row.next_attempt_at,
        )
        .values(next_attempt_at=lease)
    )
    db.commit()
    return result.rowcount == 1


def send_pending(
    db: Session, smtp_factory: SmtpFactory | None = None, limit: int = 50
) -> dict[str, int]:
    """Send ventende beskeder, hvis tid er kommet.

    Args:
        db: Sessionen. Læser og opdaterer ``notification_outbox``; læser ``group_mailbox``.
        smtp_factory: Giver en SMTP-forbindelse med ``send_message`` og ``quit``.
        limit: Højeste antal rækker pr. kald.

    Returns:
        Antal ``sent``, ``failed`` (endeligt) og ``retry`` (prøves igen).
    """
    factory = smtp_factory or _default_smtp
    now = naive_utc_now()
    rows = db.exec(
        select(NotificationOutbox)
        .where(
            NotificationOutbox.status == OutboxStatus.PENDING,
            NotificationOutbox.next_attempt_at <= now,
        )
        .order_by(NotificationOutbox.id)
        .limit(limit)
    ).all()
    result = {"sent": 0, "failed": 0, "retry": 0}
    for row in rows:
        if not _claim(db, row, now):
            continue
        db.refresh(row)
        email, error = resolve_address(db, row)
        if email is None:
            row.status = OutboxStatus.FAILED
            row.error = error
            row.updated_at = naive_utc_now()
            db.add(row)
            db.commit()
            result["failed"] += 1
            logger.warning("Notification %s failed: %s", row.id, error)
            continue
        row.email = email
        to = settings.NOTIFY_REDIRECT_TO or email
        try:
            smtp = factory()
            try:
                smtp.send_message(_message(row, to))
            finally:
                try:
                    smtp.quit()
                except Exception:  # noqa: BLE001 - forbindelsen er alligevel brugt
                    pass
        except Exception as e:  # noqa: BLE001 - alle SMTP-fejl giver et nyt forsøg
            row.attempts += 1
            row.error = f"{type(e).__name__}: {e}"[:2000]
            if row.attempts >= settings.NOTIFY_MAX_ATTEMPTS:
                row.status = OutboxStatus.FAILED
                result["failed"] += 1
            else:
                delay = settings.NOTIFY_RETRY_BASE_SECONDS * 2 ** (row.attempts - 1)
                row.next_attempt_at = naive_utc_now() + timedelta(seconds=delay)
                result["retry"] += 1
            logger.warning("Notification %s not sent (attempt %s): %s", row.id, row.attempts, e)
        else:
            row.attempts += 1
            row.status = OutboxStatus.SENT
            row.sent_at = naive_utc_now()
            row.error = None
            result["sent"] += 1
        row.updated_at = naive_utc_now()
        db.add(row)
        db.commit()
    return result


def resend(db: Session, row: NotificationOutbox) -> NotificationOutbox:
    """Sæt en fejlet besked i kø igen (nulstiller forsøg og fejl)."""
    row.status = OutboxStatus.PENDING
    row.attempts = 0
    row.error = None
    row.next_attempt_at = naive_utc_now()
    row.updated_at = naive_utc_now()
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
