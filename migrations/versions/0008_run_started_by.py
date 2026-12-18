"""``process_run.started_by`` som kolonne.

Den, der startede en kørsel i API v2, stod før i ``meta["started_by"]``. Nu er det en
kolonne med indeks, så kørsler kan filtreres og slås op på den, der startede dem, og
notifikationernes modtager ``run_starter`` kan læses direkte. Eksisterende kørsler får
værdien flyttet fra ``meta``, og nøglen fjernes fra ``meta``.

Revision ID: 0008_run_started_by
Revises: 0007_event_status_notifications
Create Date: 2026-12-18
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_run_started_by"
down_revision: str | None = "0007_event_status_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUNS = sa.table(
    "process_run",
    sa.column("id", sa.Integer),
    sa.column("meta", sa.TEXT),
    sa.column("started_by", sa.String(50)),
)


def _load(raw) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def upgrade() -> None:
    with op.batch_alter_table("process_run") as batch:
        batch.add_column(sa.Column("started_by", sa.String(length=50), nullable=True))
    op.create_index("ix_process_run_started_by", "process_run", ["started_by"])

    if op.get_context().as_sql:
        # Offline-SQL (fx SQL Server-scriptet) kan ikke læse rækkerne; flytningen af
        # værdierne fra meta sker kun, når migrationen kører mod en database.
        return
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(_RUNS.c.id, _RUNS.c.meta).where(_RUNS.c.meta.like('%"started_by"%'))
    ).all()
    for run_id, raw in rows:
        meta = _load(raw)
        starter = meta.pop("started_by", None)
        if starter is None:
            continue
        conn.execute(
            _RUNS.update()
            .where(_RUNS.c.id == run_id)
            .values(started_by=str(starter)[:50], meta=json.dumps(meta, ensure_ascii=False))
        )


def downgrade() -> None:
    if not op.get_context().as_sql:
        conn = op.get_bind()
        rows = conn.execute(
            sa.select(_RUNS.c.id, _RUNS.c.meta, _RUNS.c.started_by).where(
                _RUNS.c.started_by.is_not(None)
            )
        ).all()
        for run_id, raw, starter in rows:
            meta = _load(raw)
            meta["started_by"] = starter
            conn.execute(
                _RUNS.update()
                .where(_RUNS.c.id == run_id)
                .values(meta=json.dumps(meta, ensure_ascii=False))
            )
    op.drop_index("ix_process_run_started_by", table_name="process_run")
    with op.batch_alter_table("process_run") as batch:
        batch.drop_column("started_by")
