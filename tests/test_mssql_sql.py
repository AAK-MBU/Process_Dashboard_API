"""SQL Server-kompatibilitet: v2's SQL i SQL Server-varianten og migrationerne.

Alle sætninger, testene udfører, tjekkes automatisk i ``conftest.py``. Her tjekkes den
SQL, SQLite ikke kan udføre: SQL Server-varianterne af JSON-filtre, fritekst, facetter
og sortering, samt Alembic-migrationerne genereret som SQL Server-SQL.
"""

import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import CompileError

import app.services.run_service as run_service_module
from app.models import ProcessRun
from app.models.v2 import CountsRequest, RunFilterParams
from app.services.case_service import CaseService
from app.services.v2_runs import V2RunService
from tests.mssql_check import assert_mssql_compatible, assert_tsql_parses, compile_mssql

ROOT = Path(__file__).resolve().parent.parent


def test_checker_rejects_what_sql_server_rejects():
    with pytest.raises(CompileError):
        compile_mssql(select(ProcessRun.id).offset(10).limit(5))
    with pytest.raises(AssertionError):
        assert_tsql_parses("SELECT FROM WHERE (")


@pytest.fixture()
def as_mssql(monkeypatch):
    """Byg rå SQL i SQL Server-varianten, selv om motoren er SQLite."""
    monkeypatch.setattr(run_service_module, "dialect_name", lambda: "mssql")


def _all_filters(**overrides) -> RunFilterParams:
    values = {
        "process_id": "1,2",
        "run_status": "running,failed",
        "step_status": "action_required,failed",
        "q": "Emma_100%",
        "failed_at": 3,
        "meta_filter": ["enhed:Skole A", "enhed:Skole B", "af_gruppe:AF-gruppe 1"],
        "case_system": "sbsys",
        "case_id": "261101",
        "created_after": "2026-01-01",
        "created_before": "2026-12-31T23:59:59Z",
        "started_after": "2026-01-01",
        "finished_before": "2026-12-31",
    }
    values.update(overrides)
    return RunFilterParams(**values)


@pytest.mark.parametrize(
    "order_by",
    [
        "created_at",
        "id",
        "case_id",
        "process_name",
        "duration",
        "meta.enhed",
        "step:4.status",
        "step:4.started_at",
        "step:4.finished_at",
    ],
)
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_v2_run_statement_compiles_for_sql_server(session, as_mssql, order_by, direction):
    service = V2RunService(session)
    statement = service.statement(
        _all_filters(order_by=order_by, sort_direction=direction), "az90001"
    )
    sql = compile_mssql(statement)
    assert "JSON_VALUE(CAST(process_run.meta AS NVARCHAR(MAX))" in sql
    assert "OPENJSON" in sql
    assert_tsql_parses(sql)
    # Sidevisning som fastapi-pagination laver den: OFFSET/FETCH kræver ORDER BY.
    assert_mssql_compatible(statement.offset(50).limit(50))


@pytest.mark.parametrize("field", ["process_id", "meta.enhed", "meta.af_gruppe"])
def test_facet_statement_compiles_for_sql_server(session, as_mssql, field):
    statement = V2RunService(session).facet_statement(field, _all_filters(), "az90001")
    sql = compile_mssql(statement)
    assert_tsql_parses(sql)
    if field.startswith("meta."):
        # SQL Server kræver, at GROUP BY-udtrykket er identisk med SELECT-udtrykket.
        expr = re.escape("JSON_VALUE(CAST(process_run.meta AS NVARCHAR(MAX)), '$.\"")
        assert len(re.findall(expr, sql)) >= 3


def test_counts_and_cases_compile_for_sql_server(session, as_mssql):
    service = V2RunService(session)
    base = service.statement(_all_filters(), "az1", sort=False)
    assert_mssql_compatible(select(ProcessRun.id).where(base.whereclause))
    CountsRequest(filters=_all_filters(), buckets={"a": {"step_status": "failed"}})
    cases = CaseService(session).list_statement(
        "az1", q="B8_%", enhed="Skole B", run_status="failed"
    )
    assert_mssql_compatible(cases)
    assert_mssql_compatible(cases.offset(0).limit(20))


def _offline_mssql_sql() -> str:
    env = {**os.environ, "DATABASE_URL": "sqlite:///" + str(ROOT / ".offline-unused.db")}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-x",
            "url=mssql+pyodbc://user:pass@server/db?driver=ODBC+Driver+18+for+SQL+Server",
            "upgrade",
            "head",
            "--sql",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_migrations_generate_valid_tsql():
    sql = _offline_mssql_sql()
    batches = [b for b in re.split(r"^GO\s*$", sql, flags=re.M) if b.strip()]
    assert len(batches) > 30
    for batch in batches:
        assert_tsql_parses(batch)
    assert "CREATE TABLE [case]" in sql
    assert "ALTER COLUMN status VARCHAR(25) NOT NULL" in sql
    assert "ADD case_system VARCHAR(50) NULL" in sql


def test_migrations_build_the_model_schema_on_sqlite(tmp_path):
    """``alembic upgrade head`` på en tom database giver præcis modellernes skema."""
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from sqlmodel import SQLModel

    engine = create_engine(f"sqlite:///{tmp_path / 'migrated.db'}")
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    config.stdout = io.StringIO()
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")
    with engine.connect() as conn:
        diff = compare_metadata(
            MigrationContext.configure(conn, opts={"compare_type": True}), SQLModel.metadata
        )
    assert diff == []
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "base")


def test_started_by_moves_from_meta_to_column_and_back(tmp_path):
    """0008 flytter ``meta.started_by`` til kolonnen, og downgrade lægger den tilbage."""
    import json

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    engine = create_engine(f"sqlite:///{tmp_path / 'started_by.db'}")
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    config.stdout = io.StringIO()

    def migrate(step, target):
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            step(config, target)

    migrate(command.upgrade, "0007_event_status_notifications")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO process (id, name, meta, created_at, updated_at) "
                "VALUES (1, 'P', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        for run_id, meta in [
            (1, {"enhed": "Skole A", "started_by": "az90001"}),
            (2, {"enhed": "Skole B"}),
        ]:
            conn.execute(
                text(
                    "INSERT INTO process_run (id, process_id, entity_id, status, meta, "
                    "is_neutralized, created_at, updated_at) VALUES (:id, 1, 'x', 'RUNNING', "
                    ":meta, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": run_id, "meta": json.dumps(meta)},
            )

    migrate(command.upgrade, "0008_run_started_by")
    with engine.connect() as conn:
        rows = dict(
            (r.id, (r.started_by, json.loads(r.meta)))
            for r in conn.execute(text("SELECT id, started_by, meta FROM process_run"))
        )
    assert rows == {1: ("az90001", {"enhed": "Skole A"}), 2: (None, {"enhed": "Skole B"})}

    migrate(command.downgrade, "0007_event_status_notifications")
    with engine.connect() as conn:
        meta = conn.execute(text("SELECT meta FROM process_run WHERE id = 1")).scalar_one()
    assert json.loads(meta) == {"enhed": "Skole A", "started_by": "az90001"}
