# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

REST API for monitoring and managing business processes. Processes have ordered **steps**; each execution of a process is a **run**, and each run has **step runs** (one per step). The API persists to Microsoft SQL Server and exposes filtering, search, soft-delete/retention, API-key auth, and audit logging.

## Commands

Dependencies are managed with **uv** (not pip). Target runtime is **Python 3.11** — pin it explicitly when creating the venv, because `uv` otherwise picks the newest interpreter it can find (e.g. 3.14), for which `pydantic-core` and `pyodbc` have no wheels and fail to build from source.

```bash
uv venv --python 3.11            # pin 3.11 (uv python install 3.11 first if missing)
uv sync                          # install all deps (incl. dev) from uv.lock
uv sync --extra dev              # ensure ruff/mypy are present

# Run the API locally (requires a reachable SQL Server + .env)
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Lint / format / type-check
uv run ruff check app            # lint (line-length 100, see [tool.ruff] in pyproject.toml)
uv run ruff format app           # format
uv run mypy app                  # type-check (pydantic + sqlalchemy plugins enabled)

# Docker (local, exposes :8000)
docker compose -f docker-compose.local.yml up --build
# Docker (prod; joins external `edge` network, no published port)
docker compose up -d

# Version bump (rewrites pyproject.toml, .env.example, Dockerfile; runs `uv lock`)
uv run python scripts/update_version.py [patch|minor|major|X.Y.Z]
```

Tests live in `tests/` and run with `uv run pytest` (~1–2 min). They run against a temporary SQLite file (`tests/conftest.py` sets `DATABASE_URL` before importing the app). Every statement the tests execute is also compiled with the SQL Server dialect and parsed as T-SQL with `sqlglot` (`tests/mssql_check.py`, hooked on the engine's `before_execute`). Raw `text()` SQL that differs per dialect (JSON functions) is built by `meta_json_value` / `meta_search_sql` in `run_service.py`, which switch on `dialect_name()`; the SQL Server variants are compiled and parsed in `tests/test_mssql_sql.py`, together with the Alembic migrations generated offline as SQL Server SQL. The README references some scripts (`scripts/migrate_db.py`, `scripts/add_api_key_roles.py`) that do not exist.

**Schema changes are Alembic migrations** (`migrations/versions/`, run with `uv run alembic upgrade head`). `0001_baseline` is the 2.18.0 schema (existing databases: `alembic stamp 0001_baseline`), `0002_v2_cases` adds the v2 columns and tables. Migrations must run on SQL Server and SQLite (use `op.batch_alter_table`; SQL Server-only T-SQL behind `op.get_context().dialect.name == "mssql"`). `tests/test_mssql_sql.py` checks that `upgrade head` on SQLite yields exactly the models' schema, so a model change without a migration fails the tests. `create_all` still runs at startup for fresh dev databases (`DB_CREATE_ALL`). Deploy = `alembic upgrade head` before the new code starts, on both installations.

**mypy baseline is not clean** — the repo carries ~100 pre-existing errors, almost all SQLModel false positives where `mypy` doesn't see SQLAlchemy column operators on `T | None` fields (e.g. `Item "datetime" of "datetime | None" has no attribute "is_"` on `Process.deleted_at.is_(None)`). These are **not suppressed**; don't chase them. Only worry about *new* error kinds your change introduces.

**Git workflow:** open PRs against **`develop`**, not `main`. `main` is updated via release PRs from `develop`. Bump the version (above) as part of feature/release work.

## Architecture

Layered FastAPI app. Request flow: **endpoint → service → model**, with cross-cutting auth, auditing, and SQLAlchemy event automation.

- **`app/main.py`** — app factory. Registers CORS, the audit ASGI middleware, `fastapi-pagination`, and exception handlers mapping custom exceptions (`app/core/exceptions.py`) to HTTP responses. The lifespan hook calls `create_db_and_tables()` then `register_events()`. **The entire `/api/v1` router is gated by `verify_api_key`** (applied as a router-level dependency), so every v1 endpoint requires a valid `X-API-Key`.

- **`app/api/v1/`** — `api.py` aggregates routers under prefixes (`/processes`, `/runs`, `/steps`, `/step-runs`, `/dashboard`, `/statistics`, `/auth`, `/api-keys`, `/admin`, `/audit-logs`, `/test`). Endpoints are thin and delegate to services. Adding an endpoint module means wiring it in **three** places: a `get_*_service` factory + `*ServiceDep` alias in `dependencies.py`, an `include_router(...)` in `api.py`, and the module name in `endpoints/__init__.py`'s `__all__`.

- **`app/api/dependencies.py`** — DI wiring. Provides `get_*_service` factories and the `RequireApiKey` / `RequireAdminKey` annotated dependencies. Admin-only endpoints depend on `require_admin_key` (checks `api_key.role == "admin"`).

- **`app/services/`** — all business logic lives here. Each service takes a `Session` in its constructor. This is where queries, soft-delete filtering, status logic, and retention calculations belong.

- **`app/models/`** — SQLModel table models plus their Pydantic create/read/update schemas, colocated per entity (`process.py`, `process_run.py`, `process_step.py`, `process_step_run.py`). `enums.py` defines `StepRunStatus` and `ProcessRunStatus`. `base.py` has the `TimestampsMixin`.

- **`app/db/database.py`** — single `engine` (pool_size 10, max_overflow 20, `pool_pre_ping`). Connection URL comes from `DATABASE_URL` or is assembled from individual `DATABASE_*` settings. `SessionDep` / `get_session` provide per-request sessions.

### API v2 (experimental)

`/api/v2` (`app/api/v2/`) sits next to v1 on the same code and database; the 1.0 installation and robots keep calling v1, so **v1 changes must be additive** (new columns nullable, no response shape changes). The contract with the BFF is `docs/contract-api-v2.md` in `procesoverblik-2.0-app`.

- **Identity** (`app/api/v2/identity.py`): user endpoints depend on `V2User` — key role `bff` (else 403) and an ES256 `X-User-Assertion` (iss `pov-bff`, aud `pov-api-v2`, exp−iat ≤ 60) verified with `BFF_ASSERTION_PUBLIC_KEY[_FILE]`; `sub` is the lower-case az-ident. `V2_ALLOW_PLAIN_AZ_IDENT` accepts `X-AZ-Ident` for tests. The dependency sets `request.state.audit_user`, which the audit middleware logs.
- **Case model**: `process_run.case_system/case_id/spiff_instance_id` and `process_step.meta` live on the table models only (not the v1 schemas). Tables in `app/models/access.py`: `case`, `case_principal`, `process_run_participant`, `user_group_cache`, `workflow_type`, `mock_case_system_case`, `mock_security_group_member`. v2 response schemas are in `app/models/v2.py`; v2 step statuses rename `success`→`completed` and `optional`→`skipped` (`V2_STEP_STATUS`). `StepRunStatus.ACTION_REQUIRED` counts as running for the run status.
- **Access** (`RunAccessService.accessible_clause`): one of the user's principals (az-ident + security groups, `GroupService.principals`, memoised in `session.info` per request) in `case_principal` OR as active participant, as `EXISTS` subqueries in the paginated query. Invisible = 404. Groups: looked up at `POST /me/login`, cached in `user_group_cache` until next login / nightly expiry, fail closed. Case principals are refreshed from the case system on single-case/run access (`CaseService.sync_principals` / `sync_run_case`), not in lists. Real SBSYS (`SBSYS_CLIENT=sbsys`, `GROUP_DIRECTORY_CLIENT=sbsys`) goes through the team's shared `api-sbsys-client` in `app/integrations/sbsys.py`; fix gaps there (contribute upstream) rather than calling SBSYS around it.
- **Services**: `v2_runs.py` (filters, rows, steps, counts, facets), `case_service.py` (case list, case page with `CaseResolver`/`CaseSystemClient` from `app/integrations/case_system.py`, start run + Spiff instance in one transaction), `actions.py` (action elements and `execute`; signed refs in `app/core/action_ref.py`). `app/integrations/spiff.py` is the Spiff client (paths in `SpiffPaths`, unverified against real Spiff); `scripts/mock_spiff/` is the mock.
- **Form validation** (`app/validation/forms.py`): the API validates task data before `PUT` to Spiff (Spiff itself doesn't by default). Reference = RJSF 6.5 + ajv8 as in Spiff Arena plus Spiff's frontend extensions; `tests/test_form_validation.py` must pass every case of the conformance suite in `tests/fixtures/conformance` (copy of `procesoverblik-2.0/conformance`; override with `CONFORMANCE_DIR`). The schema comes from Spiff via `app/services/form_cache.py` (in-memory, refetched on miss), never from the client.
- **Spiff start**: `POST /v1.0/messages/{workflow_type.spiff_message_name}` carries the case data; create+run (body ignored by Spiff) is only the fallback. Start forms come from `GET /v1.0/public/messages/form/{message}` (`form_cache` per message), are validated like task data and sent as `start` with `servicekonto`/`workflow_url`; `process_step.meta.assign_from_start_field` turns a start form field into an `act` participant on that step, and such participants are the only ones who get the step's actions (`RunAccessService.may_act_on_step`).
- **Step status from Spiff** (`app/services/step_status.py`, `app/services/spiff_sync.py`): the event stream listener (`app/integrations/spiff_events.py`) stores each event in `spiff_event` and applies it before it ACKs; reconciliation against Spiff's `task-info` (after start/submit, on a stale "Åbn opgave", and a background job) calls the same idempotent functions (`mark_ready` etc.). One Spiff `task_id` = one step run (`process_step_run.spiff_task_guid`); action refs are built from it. Status changes hold `STATUS_LOCK` and load all of the run's step runs, so the `before_commit` handler computes the run status from the whole run. One uvicorn worker.
- **Notifications** (`app/services/notifications.py`): rules per process, outbox rows written in the same transaction as the status change (unique `dedup_key`), sender + daily deadline job in `app/services/background.py`. Off unless `NOTIFICATIONS_ENABLED`.
- `scripts/seed_v2_demo.py` seeds the demo (units, processes, workflow types, cases, access, participants, case-system test data, a `bff` key; `--spiff-url` creates mock-Spiff instances). `tests/test_v2_seed_demo.py` locks each test user's visible runs.

### SQLAlchemy event automation (`app/models/events.py`)

Critical, non-obvious behavior — much of the data consistency is implicit, not in the endpoints:

- `before_insert` on `ProcessStepRun` auto-populates `step_index` from the related `ProcessStep`.
- `before_commit` on the `Session` recalculates each affected parent `ProcessRun`'s status from its step runs, and manages `started_at`/`finished_at` timestamps on status transitions.
- **Deadlock constraint:** the `before_commit` handler must operate **only on objects already in the session identity map** — it deliberately avoids issuing new queries (uses `session.get`, which checks the identity map first). A previous deadlock was caused by querying inside this handler. Preserve this when editing run-status logic. The status priority order (failed > cancelled > running > completed > pending; optional steps don't block completion) lives in `ProcessRun.update_status_from_steps`.

### Writing queries — SQL Server dialect gotchas

The only target DB is SQL Server (`mssql+pyodbc`); queries may use dialect-specific constructs:
- **JSON metadata** is stored in `meta` columns. Filter/sort on nested keys with raw `JSON_VALUE(<table>.meta, '$.<key>')` via `sqlalchemy.text(...)` — see `run_service.py` (`_apply_metadata_filters` / metadata sort).
- **Date bucketing:** do **not** use SQLAlchemy's generic `Date` for `cast()` — under the mssql dialect it renders as `CAST(... AS DATETIME)` (no day truncation). Use `from sqlalchemy.dialects.mssql import DATE` so it compiles to `CAST(... AS DATE)`. See `statistics_service.py:_count_by_day`.
- Aggregation uses SQL-level `func.count()` + `group_by` (e.g. `statistics_service.py`); older code (`overview.py`) counts in Python after loading rows — prefer the former for anything that can span many runs.
- Every aggregation/list query must exclude soft-deleted rows: `.where(<Model>.deleted_at.is_(None))`.

### Soft delete & retention

Entities support soft delete and are **excluded from all list/query endpoints by default**; fetching a soft-deleted item by ID returns 404. Runs get a `scheduled_deletion_at` computed from the parent process's `retention_months` at creation (see `run_service.create_run_with_steps`). Admin cleanup endpoints neutralize PII (irreversible) on runs past their retention. Retention/neutralization logic is in `app/services/retention_service.py` and `app/models/retention.py`.

### Rerun adapter pattern

Failed step runs can be re-executed against an external orchestrator. `app/adapters/` defines `BaseRerunAdapter` and the `RerunAdapterRegistry` (singleton, selected by `RERUN_ADAPTER_TYPE`). The only implementation is `AutomationServerAdapter` (configured via `AUTOMATION_SERVER_URL` / `AUTOMATION_SERVER_TOKEN`). Add new backends by implementing `BaseRerunAdapter` and registering them in `registry.py`.

### Auditing

`app/middleware/audit_middleware_asgi.py` is the active middleware (registered in `main.py`); it records every request (user, method, path, status, duration) to the `audit_log` table, queryable via `/api/v1/audit-logs`. `audit_middleware.py` is an older variant.

## Configuration

Settings load from `.env` via pydantic-settings (`app/core/config.py`, `case_sensitive=True`). Copy `.env.example` to `.env`. `CORS_ORIGINS` must be a JSON array string. The single source of truth for the version is `pyproject.toml` / `app/version.py` — bump with `scripts/update_version.py`, don't edit by hand. SQL Server access requires ODBC Driver 18 (installed in the Docker runtime image).
