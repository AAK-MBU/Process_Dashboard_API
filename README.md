# Process Dashboard API

**Business Process Monitoring & Management Platform**

[![Docker](https://img.shields.io/badge/Docker-Ready-blue?logo=docker)](https://docker.com)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.104+-green?logo=fastapi)](https://fastapi.tiangolo.com)
[![Python](https://img.shields.io/badge/Python-3.11+-blue?logo=python)](https://python.org)
[![SQL Server](https://img.shields.io/badge/SQL%20Server-2019+-red?logo=microsoft-sql-server)](https://microsoft.com/sql-server)

> A REST API solution for real-time business process visualization, monitoring, and management.

---

## **Summary**

The Process Dashboard API provides a platform for:

- **Integration** - RESTful design for seamless third-party integration
- **Real-time Process Monitoring** - Track business process execution across multiple systems
- **Retry Management** - Automated failure recovery with configurable retry strategies  
- **Security** - Role-based API authentication with audit trails
- **Data Retention** - Configurable retention policies with GDPR-compliant data neutralization
- **Pagination** - Standardized pagination with RFC 8288 Link headers
- **Features** - Advanced filtering, search, and dashboard capabilities

## **System Architecture**

### **Technology Foundation**
```
┌─────────────────┐    ┌──────────────────┐    ┌─────────────────┐
│   Client Apps   │───>│   FastAPI Core   │───>│   SQL Server    │
└─────────────────┘    └──────────────────┘    └─────────────────┘
                                │
                                ▼
                       ┌──────────────────┐
                       │  Docker Runtime  │
                       └──────────────────┘
```

| Component | Technology | Purpose |
|-----------|------------|---------|
| **API Framework** | FastAPI 0.104+ | High-performance async web framework |
| **Data Layer** | SQLModel + SQLAlchemy 2.0 | Type-safe ORM with event-driven automation |
| **Database** | Microsoft SQL Server | Enterprise-grade persistence layer |
| **Authentication** | Custom JWT + API Keys | Multi-tier security with role-based access |
| **Pagination** | fastapi-pagination | RFC 8288 compliant pagination with Link headers |
| **Deployment** | Docker + Compose | Containerized deployment and scaling |
| **Package Management** | UV | Fast Python dependency resolution |

### **Security Architecture**

```mermaid
graph TD
    A[Client Request] --> B{API Key Valid?}
    B -->|No| C[401 Unauthorized]
    B -->|Yes| D{Role Check}
    D -->|Admin| E[Full Access]
    D -->|User| F[Data Access Only]
    E --> G[Resource Access]
    F --> G[Resource Access]
    G --> H[Audit Log]
```

## **Getting Started**

### **Prerequisites**
- Docker Desktop 4.0+
- Git
- Network access to SQL Server instance

### **Quick Deployment**

1. **Clone and Configure**
   ```bash
   git clone https://github.com/AAK-MBU/Process_Dashboard_API.git
   cd Process_Dashboard_API
   
   # Configure environment
   cp .env.example .env
   # Edit .env with your database connection details
   ```

2. **Deploy with Docker**
   ```bash
   docker-compose up -d
   ```

3. **Run Database Migrations** (before starting the new version)
   ```bash
   # Existing 2.18.0 database, once:
   docker compose run --rm api uv run alembic stamp 0001_baseline
   # Every deploy:
   docker compose run --rm api uv run alembic upgrade head
   ```
   See *Database migrations (Alembic)* under API v2 below.

4. **Initialize Security**
   ```bash
   # Create admin API key
   docker exec process-visualization-api uv run python scripts/add_api_key_roles.py
   
   # Note the returned admin key for initial setup
   ```

5. **Verify Installation**
   ```bash
   curl -H "X-API-Key: YOUR_ADMIN_KEY" \
        http://localhost:8000/api/v1/auth/verify
   ```

### **Environment Configuration**

```bash
# .env file example
DATABASE_URL=mssql+pyodbc://username:password@server/database?driver=ODBC+Driver+18+for+SQL+Server
DEBUG=false
CORS_ORIGINS='["http://localhost:3000","http://localhost:8080"]'
```

---

## **API v2 (experimental): cases, access and workflows**

`/api/v2` runs next to `/api/v1` on the same code and database. It is the API behind the BFF of Procesoverblik 2.0. The contract with the BFF (headers, endpoints and shapes) is `docs/contract-api-v2.md` in the `procesoverblik-2.0-app` repository.

### Database migrations (Alembic)

Schema changes ship as Alembic migrations in `migrations/`. **Deploy step for every installation (also the one 1.0 and the robots use): run `alembic upgrade head` before starting the new code.** The ORM selects the new `process_run` columns, so without the migration every run query fails, in v1 as well as v2.

```bash
uv run alembic upgrade head        # apply migrations (uses DATABASE_URL / DATABASE_* settings)
uv run alembic current             # show the database's revision
```

| Revision | Content |
|---|---|
| `0001_baseline` | The schema of 2.18.0 (`origin/main`) |
| `0002_v2_cases` | Nullable `process_run.case_system`, `case_id` (composite index), `spiff_instance_id`; nullable `process_step.meta`; `process_step_run.status` widened to `VARCHAR(25)` (for `ACTION_REQUIRED`); index `(run_id, step_id)`; tables `case`, `case_access`, `process_run_participant`, `workflow_type`, `mock_case_system_case` |
| `0003_workflow_message_name` | Nullable `workflow_type.spiff_message_name` |
| `0004_principals` | `case_access` → `case_principal` (`principal_type` `user`\|`group`, `principal`; existing rows become `user`); `process_run_participant.az_ident` → `principal` (`VARCHAR(100)`) + `principal_type`; nullable `case.principals_synced_at`; tables `user_group_cache`, `mock_security_group_member`; nullable `mock_case_system_case.groups` |

**Existing databases** (created by `create_all` from 2.18.0) are marked as being at the baseline once, then upgraded:

```bash
uv run alembic stamp 0001_baseline
uv run alembic upgrade head
```

On SQL Server, `0002` temporarily drops and recreates `ix_process_step_run_step_id_status` (from `scripts/create_run_indexes.sql`) if it exists, because SQL Server cannot widen a column an index uses. To review the SQL first: `DATABASE_URL=sqlite:///x.db uv run alembic -x url="mssql+pyodbc://…" upgrade head --sql`.

At startup the app still calls `create_all` for fresh development databases. Set `DB_CREATE_ALL=false` where Alembic manages the schema.

All `/api/v1` responses keep their 2.18.0 shape. The new run columns are not in v1 responses; v1 run lists only gain the filters `case_system=` and `case_id=` and the sort keys `case_system`, `case_id`, `step:<step_id>.status|started_at|finished_at`.

### Identity

Every user call needs:

| Header | Content |
|---|---|
| `X-API-Key` | A key with the role **`bff`** (any other role → 403) |
| `X-User-Assertion` | ES256 JWT signed by the BFF: `iss=pov-bff`, `aud=pov-api-v2`, `sub` = az-ident (lower case), `iat`, `exp` (≤ 60 s after `iat`), `jti`. Missing, invalid or expired → 401 |

The API verifies the JWT with the BFF's public key from `BFF_ASSERTION_PUBLIC_KEY` (PEM) or the file in `BFF_ASSERTION_PUBLIC_KEY_FILE`. `V2_ALLOW_PLAIN_AZ_IDENT=1` accepts `X-AZ-Ident` instead (tests and the local demo only). The audit log records `sub` as the user and `x-action` as the action. Create a `bff` key like any other key (`POST /api/v1/api-keys/` with `"role": "bff"`).

### Access

Access is given to **principals**: a person (`user`, an az-ident) or a security group (`group`, the group's key, compared exactly). A user's principals are their az-ident plus the security groups they are a member of.

A run belongs to a case through `(case_system, case_id)`. It is visible when one of the user's principals is on the case (`case_principal`) **or** is an active participant on the run (`process_run_participant`, optional step and validity period). The case itself (case page, case list, starting workflows) needs a principal on the case: a participant sees only their runs, through `GET /api/v2/runs/{id}` and `participant_runs` in `GET /api/v2/me/access`, and gets 404 on the case page. The check is two `EXISTS` subqueries in the paginated query, so pages, totals, counts and facets only count visible runs. Anything invisible is 404.

- **Case principals** come from the case system: the caseworker and the persons in the case's security set (`user`) and the security groups in it (`group`). They are fetched again whenever the case page, a run, an action or a rerun is accessed (and the stored ones are older than `CASE_PRINCIPALS_MAX_AGE_SECONDS`, default 0 = every access); lists use the stored principals. A case the case system no longer knows loses all principals; if the case system fails, the stored principals are kept and a warning is logged.
- **The user's groups** come from the group lookup (`app/integrations/group_directory.py`, `GROUP_DIRECTORY_CLIENT`: `sbsys` = `GET /api/bruger/information?logonid=` → `SikkerhedsgruppeIds`, or `testdata` = `mock_security_group_member`). The BFF calls `POST /api/v2/me/login` at login; the groups are stored in `user_group_cache` and hold until the next login, and at most until the nightly expiry at `GROUP_CACHE_DAILY_EXPIRY` (Danish time, default `00:00`). Without valid cached groups, the first call looks them up. If the lookup fails, access fails closed: no groups, only access given directly to the az-ident, nothing cached.

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v2/runs/` | Visible runs with steps (`icon`, `action_element` per step) |
| GET | `/api/v2/runs/overview` | Visible runs as rows (`step_counts`, `current_step`, `access.sources`) |
| GET | `/api/v2/runs/{run_id}` | One visible run with steps |
| POST | `/api/v2/runs/counts` | `{"filters": {...}, "buckets": {"name": {...}}}` → `{"name": count}` |
| GET | `/api/v2/runs/facets?field=process_id\|meta.<field>` | `[{value, label, count}]` |
| POST | `/api/v2/step-runs/{step_run_id}/rerun` | Rerun a failed step (as v1) |
| POST | `/api/v2/me/login` | Look up the caller's security groups again (BFF calls it at login) → `{az_ident, groups, group_lookup_failed}` |
| GET | `/api/v2/me/access` | The caller's groups, cases, participant runs and visible run count |
| GET | `/api/v2/cases` | Cases the caller can see, also cases without runs (`q`, `enhed`, `run_status`, paging) |
| PUT | `/api/v2/cases/{case_system}/{case_ref}` | Case page: resolve the reference, fetch the case's principals, create unknown cases; returns case, visible runs and workflow types |
| GET | `/api/v2/cases/{case_system}/{case_id}/workflows/{key}/start-form` | The workflow type's start form from its message start event in Spiff: `{schema, uiSchema}`, or `{schema: null}` without one |
| GET | `/api/v2/cases/{case_system}/{case_id}/documents` | The case's documents for the document picker in start forms: `{documents: [{id, title, date}]}`. Needs access to the case. With `SBSYS_CLIENT=testdata` a fixed sample list (`<case_id>-D1` …); the SBSYS client does not list documents yet (501) |
| POST | `/api/v2/cases/{case_system}/{case_id}/runs` | Start a workflow (`{"workflow": key, "formData": {...}}`): run, step runs, participants, Spiff process instance. Requires access to the case itself. Invalid start form data → 422 `{detail, extraErrors}`, nothing created |
| POST | `/api/v2/actions/execute` | Execute an action by its signed `ref` (`open_task` → view, `submit_task` → close or view with `extraErrors`, `rerun` → close) |

Shared run filters: `process_id` (id or comma list), `run_status`, `overdue` (`true`: a waiting step is past its deadline; `false`: none is), `my_tasks` (`true`: a waiting step is assigned to one of the caller's principals), `step_status` (`pending`, `running`, `action_required`, `completed`, `failed`, `skipped`, `cancelled`), `q`, `failed_at`, `meta_filter`, `case_system`, `case_id`, `created/started/finished_after/before`, `order_by` (run column, `meta.<field>`, `process_name`, `duration`, `deadline` (the run's last deadline), `step:<step_id>.status|started_at|finished_at`), `sort_direction`, `page`, `size`.

Admin key only: `GET|PUT|DELETE /api/v2/runs/{id}/case`, `GET|POST /api/v2/runs/{id}/participants`, `DELETE /api/v2/runs/{id}/participants/{pid}`, `GET|POST|DELETE /api/v2/admin/case-principals`, `PUT /api/v2/admin/mock-cases` (case-system test data, `access` = persons, `groups` = security groups), `GET|PUT /api/v2/admin/mock-groups` (group lookup test data), `GET|PUT /api/v2/admin/steps/{step_id}/meta` (a step's v2 setup), `GET|PUT /api/v2/admin/workflow-types`.

### Case systems, workflows and Spiff

- **Case systems** (`app/integrations/case_system.py`): each has a `CaseResolver` (SBSYS: `SBSYS_CASE_REF_KIND=sag_id|sagsnummer`) and a `CaseSystemClient` (case number, unit, principals). `SBSYS_CLIENT=sbsys` talks to SBSYS through the team's shared client [`api-sbsys-client`](https://github.com/AAK-MBU/api-sbsys-client) (pinned to v0.5.0 in `pyproject.toml`, configured with its own `SBSYS_BASE_URL`, `SBSYS_TOKEN_URL`, `SBSYS_CLIENT_ID`, `SBSYS_USERNAME`/`SBSYS_PASSWORD` or `SBSYS_CLIENT_SECRET`, and usually `SBSYS_VERIFY=system`); `SBSYS_CLIENT=testdata` uses `mock_case_system_case`. SBSYS principals are the case's `Behandler` and the persons and security groups in its security set (`/api/sag/{id}/securityset`); `LogonId` is the lower-case az-ident, group keys are SBSYS' integer group ids. Secondary caseworkers give no access in SBSYS and are not fetched. The case itself is read as SBSYS' raw answer, because the client's `Sag` model (v0.5.0) rejects cases whose `PrimaryPart` has `PartId` instead of `Id`.
- **Workflow types** (`workflow_type`): `key`, `label`, `case_system`, `process_id`, `spiff_model`. Starting one copies `enhed` and `case_number` from the case into the run's `meta`.
- **Spiff** (`app/integrations/spiff.py`): `SPIFF_URL`, and one of `SPIFF_TOKEN` (bearer), `SPIFF_API_KEY` (service account key, sent as `SpiffWorkflow-Api-Key`) or `SPIFF_CLIENT_ID` + `SPIFF_CLIENT_SECRET` + `SPIFF_TOKEN_URL`. The REST paths in `SpiffPaths` are checked against spiffworkflow-backend's `api.yml`. A workflow is started with its case data through `POST /v1.0/messages/{workflow_type.spiff_message_name}` (a message start event); `create` + `run` is the fallback for workflow types without a message name, and Spiff ignores the data there. A step is linked to a Spiff task by `process_step.meta.spiff_task_spec` (the BPMN task id); `process_step.meta.icon` holds the step's SVG icon. Calls that advance an instance (message start, `run`, task submit) use `execution_mode=synchronous`: otherwise Spiff can answer before the instance has reached its next task, which the API reads right after. Spiff stops in front of automatic steps and start events that have `instructionsForEndUser` and leaves the rest to a background job (every 10 seconds by default); with Celery it queues the instance. If Spiff has a certificate from an internal CA, mount the host's bundle over certifi's, because httpx does not use the system store: `/etc/ssl/certs/ca-certificates.crt:/app/.venv/lib/python3.11/site-packages/certifi/cacert.pem:ro`. The cause of a 502 "Spiff is unavailable" is in the log ("Spiff call failed").
- **Start forms**: a workflow type whose message start event has a form (`formJsonSchemaFilename` in Spiff) gets it from `GET /v1.0/public/messages/form/{message}` (cached per message for 5 minutes). The service account needs `read` on `/public/*` in Spiff (part of Spiff's `BASIC` macro). Start data is validated like task data and sent in the start message as `start`, next to `servicekonto` (`SPIFF_SERVICE_ACCOUNT`, default `procesoverblik_api`; models put it in `lane_owners`) and `workflow_url` (`WORKFLOW_APP_URL`, if set). A step with `meta.assign_from_start_field` gets the az-ident in that start form field as participant with `act`; when a step has such participants, only they get and may use its actions ("Opgaven er tildelt en anden." for others). A step with `meta.assign_group_from_start_field` gets the SBSYS security group whose id is in that field, the same way; members see the run even without access to the case. The model fixes the group with a required, read-only field with one allowed value (`readOnly`, `default` and a single `oneOf`/`const`), so another value is rejected with 422. If the group is missing, the start is refused, because an unassigned step is open to everyone who sees the run.
- **Outcome**: a task form can name its decision with `ui:outcome` at the top of its uiSchema: `{"field": "<field>", "values": {"<value>": {"label": "Afvist", "kind": "positive|negative|neutral"}}, "details": ["<field>", …]}`. When the task is submitted, the API stores `{value, label, kind, by, at, details: [{label, value}]}` in `process_step_run.outcome` (migration `0005`): the decision, who sent it (az-ident) and when, and only the fields listed in `details`, labelled with their schema titles. A value missing from `values` gets its option title and `neutral`. Without `ui:outcome`, or with an invalid one (logged), nothing is stored. A rerun clears it. API v2 returns it on each step, and a completed run gets `outcome` from its latest step with one. API v1 does not show it. RJSF ignores the key, so the form looks the same in Spiff.
- **Deadlines**: a step with `meta.due_from_start_field` gets the date in that start form field as `process_step_run.due_date` (migration `0006`); an empty field gives no deadline. Deadlines are dates in Danish time. API v2 returns `due_date` and `overdue` (waiting, i.e. `action_required` or `running`, and past the date) per step, and `deadline` (the latest step deadline) and `overdue` per run. The model can require a date from today with `minimumDate: "today"`.
- **Documents in start forms**: a start form field with `ui:widget: "sbsys-documents"` is a list of document ids from the case. The API checks that every chosen id is on the case (else 422) and sends only the ids to Spiff.
- **Run starter**: the az-ident of the user who started a run in v2 is stored in `process_run.started_by` (migration `0008`, indexed) and returned as `started_by` on runs. It is cleared when a run is neutralized.
- **Child's name**: the name of the case's primary party (SBSYS `PrimaryPart.Navn`) is stored on the case (`case.navn`, migration `0006`), returned as `navn` on the case and copied to `meta.navn` on runs started in the portal. Cases created before are filled in the next time they are opened.
- **Step status from Spiff** (`app/services/step_status.py`, migration `0007`): Spiff decides which step waits. The event stream listener and the reconciliation against Spiff's `task-info` call the same idempotent status functions. A run is found by `spiff_instance_id`, a step by `process_step.meta.spiff_task_spec` (multi-instance children `<id> [child]` belong to the same step), and a step run by `process_step_run.spiff_task_guid` (Spiff's `task_id`). One `task_id` is one step run: a new `task_id` for a step takes the step's empty step run from the start, or a new step run is created (the flow came back to the step; history is kept); a known `task_id` that becomes ready again (retry after an error) reuses its step run and counts `rerun_count`. The step run keeps Spiff's `last_state_change` of the state it shows (`spiff_last_state_change`); an older state (an event delivered late) is ignored. Task states map as `READY` → `action_required` for user/manual tasks and `running` for other tasks, `COMPLETED` → `completed`, `ERROR` → `failed`, `CANCELLED` → `cancelled`; `FUTURE`/`WAITING` change nothing. An `ERROR` on a task without a step (e.g. a hidden script task) fails the last completed Spiff step with the task id in `failure`, and clears again when that task completes. `spiff.workflow` "Workflow completed" (top level only) ends the run: Spiff steps without a task become `skipped`; "Workflow cancelled" (termination) makes the run `cancelled`. The API reconciles the instance right after its own calls to Spiff (start, submit), when "Åbn opgave" finds the task no longer ready, and in a background job every `SPIFF_RECONCILE_INTERVAL_SECONDS` for runs with open steps (`POST /api/v2/admin/runs/{id}/reconcile` does it on demand).
- **Form validation** (`app/validation/forms.py`): Spiff does not validate task data on submit unless `SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA=true`, and then it only reports the first error in English. The API therefore validates before it submits, like RJSF 6.5 + ajv8 in Spiff Arena (draft-07, ajv-formats, ajv-errors `errorMessage`, `data-url`) plus Spiff's frontend rules (required boolean, `minimumDate`/`maximumDate` with "today" in Danish time, `date-range`, `numeric-range`). All errors come back at once as RJSF `extraErrors`, keyed by field path. The schema is the one Spiff gave when the task was opened (kept server-side per run, step run and task for at least the ref lifetime; fetched again on a miss), never one from the client. `tests/test_form_validation.py` runs the RJSF conformance suite (`tests/fixtures/conformance`, or `CONFORMANCE_DIR`).
- **Submit outcome**: if Spiff still rejects the data (`task_data_validation_error`), its message is shown at the top of the form and a "validators disagree" warning is logged. Otherwise the outcome is stored and the run is reconciled at once, so the next task shows right away. If the process instance ends in `error`, the failed task in Spiff marks the step failed with Spiff's message (shown as `action_element.error`).
- **Actions** are signed with `ACTION_REF_SECRET` (HS256, valid `ACTION_REF_TTL_SECONDS`, bound to the user). An `action_required` step run with a Spiff task (`spiff_task_guid`) offers "Åbn opgave" (title = the step's name; lists do not call Spiff); opening it fetches the task with its form from Spiff and answers 409 if Spiff has moved on. A failed rerunnable step offers "Genstart step".
- A mock Spiff for development lives in `scripts/mock_spiff/` (FastAPI, own Dockerfile) with the two demo models, their start messages and Danish forms. Like Spiff it accepts any data on submit; `SPIFFWORKFLOW_BACKEND_VALIDATE_USER_TASK_DATA_AGAINST_SCHEMA=true` emulates Spiff's single-message 400, `MOCK_SPIFF_API_KEY` requires `SpiffWorkflow-Api-Key`, and `POST /mock/process-instances/{id}/fail-next-submit` makes the next submit fail the instance (the submitted task is `COMPLETED` and a script task `Task_send_brev` is `ERROR` in `task-info`), and `POST /mock/process-instances/{id}/terminate` terminates it.

### Setting up a workflow on a hosted API

Everything a workflow type needs can be set up over HTTP with an admin key, so no script has to run against the database:

1. `POST /api/v1/processes/` and `POST /api/v1/steps/`: the process and its steps.
2. `PUT /api/v2/admin/steps/{step_id}/meta`: each step's v2 setup, which v1 does not show: `spiff_task_spec` (the BPMN id of the Spiff task), `assign_from_start_field` (start-form field whose az-ident becomes a participant with `act` on the step), `assign_group_from_start_field` (start-form field with the id of the SBSYS security group that becomes one) and `icon`.
3. `PUT /api/v2/admin/workflow-types`: `key`, `label`, `case_system`, `process_id`, `spiff_model`, `spiff_message_name`.
4. With `SBSYS_CLIENT=testdata`: `PUT /api/v2/admin/mock-cases` (and `PUT /api/v2/admin/mock-groups`) for test cases.

`tests/test_v2_start_form.py` sets up the Sprog+ flow this way (model `procesoverblik-workflow-test/sprog-plus`, message `procesoverblik_sprog_plus_start`; copies of the model for mock Spiff in `scripts/mock_spiff/sprog_plus/`).

### Demo data and local stack

`scripts/seed_v2_demo.py` seeds units Skole A–D and Dagtilbud Øst (AF-gruppe 1: A, B; AF-gruppe 2: C, D, Dagtilbud Øst), the processes Godkendelsesflow and Sprog-plus with their workflow types, 26 runs each on its own SBSYS case (`SBSYS-26-A101` …), case principals (the school leader as a person, the AF group's security group `sg-af-1`/`sg-af-2`, whose member is the AF employee), participants, case-system test data (including `SBSYS-26-x901` cases the API does not know yet) and a `bff` API key. All names, CPR numbers and case numbers are made up.

```bash
uv run python scripts/seed_v2_demo.py                         # prints the bff key once
uv run python scripts/seed_v2_demo.py --bff-key-out key.txt   # writes it (mode 600)
uv run python scripts/seed_v2_demo.py --reset --spiff-url http://localhost:8080
```

| Test user | az-ident | Access via | Visible runs |
|---|---|---|---|
| Skoleleder 1–4 | `az90001`–`az90004` | Case access: own school | 6 each |
| AF-medarbejder 1 | `az90011` | Case access: AF-gruppe 1 | 12 |
| AF-medarbejder 2 | `az90012` | Case access: AF-gruppe 2 | 14 |
| PUF-medarbejder 1 | `az90021` | Participant only | 3 |
| PUF-medarbejder 2 | `az90022` | Participant only | 5 |

The seed runs against the database in `.env`/`DATABASE_URL` and is meant for local development only; a hosted installation is set up through the admin endpoints instead (see *Setting up a workflow on a hosted API*). The mock Spiff (`scripts/mock_spiff/`) has its own Dockerfile.

### Tests

```bash
uv sync --extra dev
uv run pytest
```

The tests run on a temporary SQLite database. Every statement they execute is also compiled with the SQL Server dialect and parsed as T-SQL with `sqlglot` (`tests/mssql_check.py`); the SQL Server variants of the raw JSON SQL and the migrations (offline `--sql`) are checked in `tests/test_mssql_sql.py`.

---

## **Authentication & Authorization**

### **Access Control Model**

The API implements a two-tier role-based access control system:

| Role | Capabilities | Use Cases |
|------|-------------|-----------|
| **Administrator** | • Full API access<br>• API key management<br>• User administration<br>• System configuration | System administrators, DevOps teams |
| **User** | • Process data access<br>• Read/write operations<br>• Dashboard access<br>• Monitoring capabilities | Applications, end users, integrations |

### **API Key Management**

#### **Create API Key** (Administrator Only)
```http
POST /api/v1/api-keys/
X-API-Key: {ADMIN_KEY}
Content-Type: application/json

{
  "name": "Production Application Key",
  "description": "API key for production dashboard application",
  "role": "user",
  "expires_at": "2025-12-31T23:59:59Z"
}
```

**Response:**
```json
{
  "id": 5,
  "name": "Production Application Key",
  "role": "user",
  "key_prefix": "Secrect_key_prefix",
  "key": "Secrect_key_",
  "created_at": "2025-10-03T10:30:00Z",
  "expires_at": "2025-12-31T23:59:59Z"
}
```

> **Security Notice**: API keys are only displayed once during creation. Store them securely.

#### **List API Keys** (Administrator Only)
```http
GET /api/v1/api-keys/
X-API-Key: {ADMIN_KEY}
```

#### **Revoke API Key** (Administrator Only)
```http
DELETE /api/v1/api-keys/{key_id}
X-API-Key: {ADMIN_KEY}
```

### **Authentication Endpoints**

#### **Verify API Key**
```http
GET /api/v1/auth/verify
X-API-Key: {API_KEY}
```

**Response:**
```json
{
  "status": "valid",
  "message": "API key is valid",
  "key_info": {
    "id": 5,
    "name": "Production Application Key",
    "role": "user",
    "usage_count": 127,
    "last_used_at": "2025-10-03T10:29:45Z",
    "is_active": true
  }
}
```

#### **Get Current Key Details**
```http
GET /api/v1/auth/me
X-API-Key: {API_KEY}
```

---

## **Data Retention & Privacy Management**

### **Overview**

The API implements comprehensive data retention and privacy management capabilities to support GDPR compliance and data lifecycle management.

### **Key Features**

- **Soft Delete** - Recoverable deletion with retention periods. Soft-deleted items are automatically hidden from all API responses.
- **Configurable Retention** - Set custom retention periods per process (e.g., 6, 12, 48 months)
- **Automatic Neutralization** - Scheduled removal of personally identifiable information (PII)
- **Audit Trail** - Complete tracking of all deletion and neutralization operations

### **Retention Policy Management**

#### **Set Retention Period for Process**
```http
PUT /api/v1/processes/{process_id}/retention
X-API-Key: {ADMIN_KEY}
Content-Type: application/json

{
  "retention_months": 12
}
```

**Common Retention Periods:**
- `6` - 6 months (short-term operational data)
- `12` - 1 year (standard business processes)
- `48` - 4 years (regulatory compliance requirements)
- `null` - No automatic retention (manual cleanup only)

#### **Soft Delete Process**
```http
DELETE /api/v1/processes/{process_id}
X-API-Key: {ADMIN_KEY}
```

**Behavior:**
- Process marked as deleted (not permanently removed)
- All associated runs and steps marked as deleted
- Soft-deleted items are automatically hidden from all list endpoints and queries
- Accessing a soft-deleted item by ID returns 404 (not found)
- Data remains recoverable until retention period expires
- Use the restore endpoint to make the process visible again

#### **Restore Deleted Process**
```http
POST /api/v1/processes/{process_id}/restore
X-API-Key: {ADMIN_KEY}
```

#### **Soft Delete Process Run**
```http
DELETE /api/v1/runs/{run_id}
X-API-Key: {ADMIN_KEY}
```

#### **Restore Deleted Run**
```http
POST /api/v1/runs/{run_id}/restore
X-API-Key: {ADMIN_KEY}
```

#### **List Soft-Deleted Runs**
```http
GET /api/v1/runs/?include_deleted=true
X-API-Key: {ADMIN_KEY}
```

**Behavior:**
- `include_deleted=true` requires an admin API key (403 otherwise)
- Returns both active and soft-deleted runs; check `deleted_at` to tell them apart
- Useful for finding the `run_id` of a run you want to restore

### **Data Neutralization**

#### **Neutralize Run Data** (Remove PII)
```http
POST /api/v1/runs/{run_id}/neutralize
X-API-Key: {ADMIN_KEY}
```

**Neutralization Process:**
1. `entity_id` - Replaced with "NEUTRALIZED_{run_id}"
2. `entity_name` - Set to null
3. `meta` - Sensitive fields removed from JSON metadata
4. `is_neutralized` - Flag set to true (irreversible)

**Example Before:**
```json
{
  "entity_id": "12345678-1234",
  "entity_name": "John Doe",
  "meta": {
    "email": "john.doe@example.com",
    "phone": "+45 12 34 56 78",
    "address": "Main Street 123"
  }
}
```

**Example After:**
```json
{
  "entity_id": "NEUTRALIZED_42",
  "entity_name": null,
  "meta": {
    "department": "Sales",
    "region": "EMEA"
  },
  "is_neutralized": true
}
```

### **Administrative Cleanup**

#### **Get Cleanup Statistics**
```http
GET /api/v1/admin/cleanup/stats?limit=10
X-API-Key: {ADMIN_KEY}
```

**Response:**
```json
{
  "total_due_for_neutralization": 150,
  "sample_run_ids": [42, 43, 44, 45, 46, 47, 48, 49, 50, 51]
}
```

#### **Trigger Batch Neutralization**
```http
POST /api/v1/admin/cleanup/neutralize?limit=100&dry_run=false
X-API-Key: {ADMIN_KEY}
```

**Parameters:**
- `limit` - Maximum number of runs to process (default: 100, max: 1000)
- `dry_run` - Preview only without making changes (default: true)

**Response:**
```json
{
  "neutralized_count": 87,
  "failed_count": 0,
  "neutralized_run_ids": [42, 43, 44, ...],
  "failed_run_ids": []
}
```

### **Retention Workflow**

```
Process Run Created
        │
        ▼
[scheduled_deletion_at = created_at + retention_months]
        │
        ▼
    Time Passes
        │
        ▼
[scheduled_deletion_at reached]
        │
        ▼
Admin Triggers Cleanup
        │
        ▼
[PII Neutralized - Irreversible]
        │
        ▼
[Run retained for statistical/audit purposes]
```

---

## **Core API Reference**

### **Process Management**

#### **List Processes**
```http
GET /api/v1/processes/
X-API-Key: {API_KEY}

# Pagination Parameters
?page=1&size=50
```

**Response:**
```json
{
  "items": [
    {
      "id": 1,
      "name": "Customer Onboarding",
      "meta": {...},
      "created_at": "2025-10-03T10:00:00Z",
      "updated_at": "2025-10-03T10:00:00Z"
    }
  ],
  "total": 150,
  "page": 1,
  "size": 50,
  "pages": 3
}
```

**Response Headers:**
```
Link: <http://api/v1/processes/?page=1&size=50>; rel="first", 
      <http://api/v1/processes/?page=3&size=50>; rel="last",
      <http://api/v1/processes/?page=2&size=50>; rel="next"
X-Total-Count: 150
X-Page: 1
X-Page-Size: 50
X-Total-Pages: 3
```

**Pagination Parameters:**
- `page` - Page number (default: 1, minimum: 1)
- `size` - Items per page (default: 50, maximum: 100)

**Note:** Only returns active (non-deleted) processes. Soft-deleted processes are automatically excluded.

#### **Create Process**
```http
POST /api/v1/processes/
X-API-Key: {API_KEY}
Content-Type: application/json

{
  "name": "Customer Onboarding",
  "meta": {
    "description": "Automated customer onboarding workflow",
    "department": "Customer Success",
    "owner": "system.automation",
    "version": "2.1.0"
  }
}
```

#### **Get Process Details**
```http
GET /api/v1/processes/{process_id}
X-API-Key: {API_KEY}
```


#### **Global Search Across Runs**
```http
GET /api/v1/runs/search?q={search_term}&process_id={id}
X-API-Key: {API_KEY}

# Search examples
?q=Viby&process_id=1&page=1&size=50           # Search in specific process
?q=completed                                   # Search across all processes
?q=12345678                                    # Search by entity ID
```


**Response:**
```json
{
  "items": [
    {
      "id": 42,
      "process_id": 1,
      "entity_id": "CUST-001",
      "entity_name": "Viby Clinic",
      "status": "completed",
      "meta": {
        "clinic": "Viby",
        "region": "Central"
      },
      "steps": [
        {
          "id": 101,
          "name": "Step 1",
          "status": "completed"
          // ... other step fields ...
        }
        // ... more steps ...
      ],
      "matches": [
        {
          "field": "entity_name",
          "value": "Viby Clinic"
        },
        {
          "field": "meta.clinic",
          "value": "Viby"
        }
      ]
    }
  ],
  "total": 15,
  "page": 1,
  "size": 50,
  "pages": 1
}
```

**Features:**
- **Automatic field detection** - Searches across all relevant fields
- **Match annotations** - Shows which fields matched and their values
- **Case-insensitive** - Finds matches regardless of case
- **Partial matching** - Finds substrings within values
- **Standard fields** - Always searches: `entity_id`, `entity_name`, `status`
- **Metadata fields** - Searches custom fields when `process_id` is provided
- **Steps included** – Each search result now includes an array of related steps for the process run.

**Query Parameters:**
- `q` - Search term (required, minimum 1 character)
- `process_id` - Optional process ID to search within and include metadata fields
- `page` - Page number (default: 1)
- `size` - Items per page (default: 50, maximum: 100)

#### **Query Process Runs** (Precise Filtering)
```http
GET /api/v1/runs/
X-API-Key: {API_KEY}

# Advanced Filtering with Pagination
?entity_name=Acme
&run_status=completed
&created_after=2025-10-01T00:00:00Z
&created_before=2025-10-31T23:59:59Z
&meta_filter=priority:high
&meta_filter=environment:production
&failed_at=3
&include_deleted=false
&order_by=created_at
&sort_direction=desc
&page=1
&size=50
```

**Response:**
```json
{
  "items": [
    {
      "id": 42,
      "process_id": 1,
      "entity_id": "CUST-20251003-001",
      "entity_name": "Acme Corporation",
      "status": "completed",
      "meta": {...},
      "started_at": "2025-10-03T10:00:00Z",
      "finished_at": "2025-10-03T10:15:00Z"
    }
  ],
  "total": 250,
  "page": 1,
  "size": 50,
  "pages": 5
}
```

**Query Parameters:**
- **Filters:**
  - `process_id` - Filter by process ID
  - `entity_id` - Filter by entity ID (exact match)
  - `entity_name` - Partial match on entity name
  - `run_status` - Filter by run status (`pending`, `running`, `completed`, `failed`, `cancelled`). Several may be given separated by commas, e.g. `run_status=failed,cancelled`. An unknown status returns `400`
  - `q` - Free text, partial and case-insensitive, matched against `entity_id`, `entity_name` and the run's top-level metadata values in **every** process. Unlike `/runs/search`, it combines with all the other filters
  - `is_neutralized` - `true` or `false`; omit to include both
  - `started_after`, `started_before` - Date filters (ISO 8601 format, inclusive)
  - `finished_after`, `finished_before` - Date filters (ISO 8601 format, inclusive)
  - `created_after`, `created_before` - Date filters (ISO 8601 format, inclusive)
  - A malformed date returns `400`
  - `meta_filter` - Filter by metadata (format: `field:value`). Can be specified multiple times for multiple filters. **Logic**: Multiple values for the same field are OR'd together, different fields are AND'd together. Example: `meta_filter=clinic:A&meta_filter=clinic:B&meta_filter=name:X` returns `(clinic=A OR clinic=B) AND name=X`
  - `failed_at` - Filter runs that failed at a specific step_id (e.g., `failed_at=3` shows only runs that failed at step 3)
  - `include_deleted` - Include soft-deleted runs in the result (default: `false`). **Requires an admin API key** - a non-admin key gets `403 Admin access required to include soft-deleted runs`
- **Sorting:**
  - `order_by` - Field to sort by (default: `created_at`): any run column (`id`, `process_id`, `entity_id`, `entity_name`, `status`, `started_at`, `finished_at`, `created_at`, `updated_at`, `is_neutralized`, `deleted_at`, `scheduled_deletion_at`), `process_name`, `duration`, or `meta.<field>`. Anything else returns `400`; it used to fall back to `created_at` silently. `id` is always added as a tie-breaker, so pages don't reshuffle between requests
  - `sort_direction` - Sort direction: `asc` or `desc` (default: `desc`)
- **Metadata field names** (in `meta_filter` and `order_by=meta.<field>`) may contain letters, digits, `_`, `-` and spaces, with `.` between nested keys. Anything else returns `400`
- **Pagination:**
  - `page` - Page number (default: 1)
  - `size` - Items per page (default: 50, maximum: 100)

**Note:** By default only active (non-deleted) runs are returned. Admin keys can pass `include_deleted=true` to include soft-deleted runs; the `deleted_at` field on each run tells them apart (`null` for active runs).

#### **Process Runs Overview** (table rows)
```http
GET /api/v1/runs/overview
X-API-Key: {API_KEY}
```

Takes exactly the same filters, sorting and pagination as `GET /api/v1/runs/`. Each item is a flat row for a table instead of a run with its full `steps` list:

```json
{
  "id": 42,
  "process_id": 1,
  "process_name": "Citizen Onboarding",
  "entity_id": "CUST-20251003-001",
  "entity_name": "Acme Corporation",
  "status": "failed",
  "meta": {...},
  "started_at": "2025-10-03T10:00:00",
  "finished_at": "2025-10-03T10:15:00",
  "duration_seconds": 900.0,
  "created_at": "2025-10-03T09:59:58",
  "updated_at": "2025-10-03T10:15:00",
  "is_neutralized": false,
  "deleted_at": null,
  "scheduled_deletion_at": "2026-10-03T09:59:58",
  "step_count": 3,
  "failed_step_count": 1,
  "failed_steps": ["Send letter"]
}
```

A page costs a fixed number of queries (the count, the runs, and one each for their step runs, steps and processes) whatever its size, where `GET /runs/` loads each run's steps with a query of its own. Fetch `GET /api/v1/runs/{run_id}` for one run's steps. For large tables, run `scripts/create_run_indexes.sql` once.

> **💡 Tip:** Use **Global Search** for quick lookups when you don't know the exact field, or **Query Process Runs** for precise filtering with multiple criteria and sorting.

> **📚 Detailed Documentation:** See [documentation/search_with_matches.md](documentation/search_with_matches.md) for comprehensive search examples, implementation details, and client code samples.

#### **Get Process Run Details**
```http
GET /api/v1/runs/{run_id}
X-API-Key: {API_KEY}
```

#### **Update Process Run Metadata**
```http
PATCH /api/v1/runs/{run_id}/metadata
X-API-Key: {API_KEY}
Content-Type: application/json

{
  "meta": {
    "priority": "high",
    "source": "automated"
  }
}
```

**Security:** Requires admin API key.

**Behavior:** Only updates existing metadata fields. Returns HTTP 400 error if any unknown metadata keys are provided.

**Example:**
- If run has metadata `{"priority": "low", "status": "pending"}`
- And you send `{"priority": "high", "status": "completed"}` → Success
- And you send `{"priority": "high", "new_field": "value"}` → HTTP 400 Error: "Unknown metadata keys: ['new_field']. Existing keys: ['priority', 'status']"

#### **Get Filter Metadata (Combined)**
```http
GET /api/v1/processes/{process_id}/filter-metadata
X-API-Key: {API_KEY}
```

**Purpose:** Get complete filter metadata in a single request. This combines:
- Field definitions (types, descriptions, sortable/filterable info)
- Available metadata filter values from existing runs

**Response Example:**
```json
{
  "process_id": 1,
  "process_name": "Aktindsigt Process",
  "searchable_fields": {
    "standard_fields": {
      "entity_id": {
        "type": "string",
        "description": "Entity identifier",
        "sortable": true,
        "filterable": true
      },
      "status": {
        "type": "enum",
        "values": ["pending", "running", "completed", "failed", "cancelled"],
        "sortable": true,
        "filterable": true
      }
    },
    "metadata_fields": {
      "clinic": {
        "type": "string",
        "description": "Metadata field: clinic",
        "sortable": true,
        "filterable": true,
        "filter_format": "meta_filter parameter: field:value"
      }
    }
  },
  "metadata_filters": {
    "clinic": ["Aarhus Central", "Odense", "Viby"],
    "cpr": ["1234567890", "9876543210"],
    "status": ["active", "completed", "pending"]
  },
  "all_sortable_fields": ["id", "entity_id", "status", "meta.clinic"],
  "all_filterable_fields": ["entity_id", "status", "meta.clinic"],
  "field_count": {
    "standard": 8,
    "metadata": 3,
    "total": 11
  }
}
```

**Usage in Frontend:**
1. Call this endpoint once when loading the filter/search UI
2. Use `searchable_fields` to determine available fields and their types
3. Use `metadata_filters` to populate dropdown options
4. Build filters: `GET /api/v1/runs/?process_id=1&meta_filter=clinic:Viby`

**Benefits:**
- Single API call instead of multiple requests
- Consistent data (fields and values fetched together)
- Includes field type information for proper UI controls

**Notes:**
- Only includes active (non-deleted) runs
- Metadata filter values are unique and sorted alphabetically
- Field definitions come from process schema
- Filter values come from actual run data

### **Step Management**

#### **List Process Steps**
```http
GET /api/v1/steps/process/{process_id}
X-API-Key: {API_KEY}
```

**Note:** Only returns active (non-deleted) steps. Soft-deleted steps are automatically excluded.

#### **Get Rerunnable Steps**
```http
GET /api/v1/steps/process/{process_id}/rerunnable
X-API-Key: {API_KEY}
```

**Note:** Only returns active (non-deleted) steps. Soft-deleted steps are automatically excluded.

### **Step Execution Management**

#### **Update Step Execution Status**
```http
PATCH /api/v1/step-runs/{step_run_id}
X-API-Key: {API_KEY}
Content-Type: application/json

{
  "status": "success",
  "started_at": "2025-10-03T10:15:00Z",
  "finished_at": "2025-10-03T10:17:30Z",
  "meta": {
    "processing_time_ms": 150000,
    "records_processed": 1247,
    "error_details": null,
    "output_location": "s3://bucket/outputs/run-123.json"
  }
}
```

> **Behavior:**
> - If you omit `finished_at` in the payload and set `status` to a finished state (`success` or `failed`), the system will automatically set `finished_at` to the current time.
> - If you provide a `finished_at` value, it will be used as-is.
> - If you omit `started_at` in the payload and set `status` to `running`, the system will automatically set `started_at` to the current time.
> - If you provide a `started_at` value, it will be used as-is.

> **Note:** When a step run's status is updated, the parent process run's status is automatically recalculated and updated based on all step statuses. Additionally, the process run's `started_at` and `finished_at` timestamps are automatically managed:
> - `started_at` is set when transitioning from PENDING to RUNNING
> - `finished_at` is set when transitioning to terminal states (COMPLETED, FAILED, CANCELLED)
> - `finished_at` is cleared when transitioning from terminal back to non-terminal states
> All automation is handled by SQLAlchemy event handlers.

#### **Rerun Failed Step**
```http
POST /api/v1/step-runs/{step_run_id}/rerun
X-API-Key: {API_KEY}
Content-Type: application/json

{
  "meta": {
    "rerun_reason": "Temporary network issue resolved",
    "initiated_by": "admin.user",
    "rerun_strategy": "full_retry"
  }
}
```

**Response:**
```json
{
  "id": 156,
  "original_step_run_id": 123,
  "status": "pending",
  "created_at": "2025-10-03T10:30:00Z",
  "message": "Step rerun initiated successfully"
}
```

---

## **Rerun System Architecture**

### **Configurable Rerun Strategy**

Process steps can be configured for intelligent rerun capabilities:

```json
{
  "is_rerunnable": true,
  "rerun_config": {
    "subprocess_id": "data_extraction_v2",
    "api_endpoint": "https://api.external-system.com/process",
    "timeout_seconds": 300,
    "max_retries": 3,
    "retry_delays": [60, 120, 300],
    "failure_conditions": ["network_error", "timeout", "rate_limit"]
  }
}
```

### **Rerun Workflow**

```mermaid
sequenceDiagram
    participant U as User
    participant API as Process API
    participant DB as Database
    participant EXT as External System
    
    U->>API: POST /step-runs/{id}/rerun
    API->>DB: Validate step is rerunnable
    API->>DB: Create new StepRun record
    API->>EXT: Execute configured subprocess
    EXT-->>API: Return results
    API->>DB: Update step status
    API->>U: Return rerun status
```

### **Dashboard Integration**

```http
GET /api/v1/dashboard/process/{process_id}
X-API-Key: {API_KEY}
```

**Note:** Dashboard only shows active (non-deleted) runs. Soft-deleted runs are automatically excluded.

**Response:**
```json
{
  "process": {
    "id": 1,
    "name": "Customer Onboarding",
    "total_steps": 8
  },
  "runs": [
    {
      "id": 123,
      "entity_name": "Acme Corp",
      "status": "completed",
      "success_rate": 87.5
    }
  ],
  "statistics": {
    "total_runs": 1247,
    "completed_runs": 1156,
    "failed_runs": 45,
    "running_runs": 46,
    "average_completion_time": "00:14:32"
  }
}
```

### **Process Steps**

#### **List Process Steps**
```http
GET /api/v1/steps/process/{process_id}
X-API-Key: {API_KEY}
```

**Response:**
```json
{
  "items": [
    {
      "id": 1,
      "process_id": 1,
      "name": "Data Validation",
      "description": "Validate input data",
      "order": 1,
      "is_optional": false,
      "is_rerunnable": true,
      "rerun_config": {
        "subprocess_id": "validate_data_v2",
        "max_retries": 3
      }
    }
  ]
}
```

#### **Create Process Step**
```http
POST /api/v1/steps/process/{process_id}
X-API-Key: {ADMIN_KEY}
Content-Type: application/json

{
  "name": "Data Validation",
  "description": "Validate input data",
  "order": 1,
  "is_optional": false,
  "is_rerunnable": true,
  "rerun_config": {
    "subprocess_id": "validate_data_v2",
    "max_retries": 3
  }
}
```

#### **Get Rerunnable Steps**
```http
GET /api/v1/steps/process/{process_id}/rerunnable
X-API-Key: {API_KEY}
```

Returns only steps that are configured as rerunnable (useful for UI to show which steps can be retried after failure).

### **Audit Logs**

The API automatically logs all API requests and modifications for compliance and debugging.

#### **List Audit Logs**
```http
GET /api/v1/audit-logs/
X-API-Key: {ADMIN_KEY}
```

**Query Parameters:**
- `user_email` - Filter by user email
- `action` - Filter by action type
- `method` - Filter by HTTP method (GET, POST, PATCH, DELETE)
- `path` - Filter by path (partial match)
- `status_code` - Filter by HTTP status code
- `min_duration` - Filter by minimum duration in milliseconds
- `page` - Page number (default: 1)
- `size` - Items per page (default: 50)

**Response:**
```json
{
  "items": [
    {
      "id": 1,
      "user_email": "admin@company.com",
      "action": "create_run",
      "method": "POST",
      "path": "/api/v1/runs/",
      "status_code": 201,
      "duration_ms": 145.5,
      "ip_address": "192.168.1.100",
      "created_at": "2025-10-03T10:30:00Z"
    }
  ],
  "total": 5234,
  "page": 1,
  "size": 50,
  "pages": 105
}
```

#### **List Unique Audit Users**
```http
GET /api/v1/audit-logs/users
X-API-Key: {ADMIN_KEY}
```

Returns a list of all unique user emails that have made requests.

#### **List Unique Actions**
```http
GET /api/v1/audit-logs/actions
X-API-Key: {ADMIN_KEY}
```

Returns a list of all unique actions performed (create_run, update_run, delete_run, etc.).

#### **Get Audit Statistics**
```http
GET /api/v1/audit-logs/stats?hours=24&user_email=admin@company.com
X-API-Key: {ADMIN_KEY}
```

**Query Parameters:**
- `hours` - Stats for the last N hours (default: 24)
- `user_email` - Optional filter by specific user

**Response:**
```json
{
  "total_requests": 1247,
  "successful_requests": 1210,
  "error_requests": 37,
  "success_rate": 97.03,
  "average_duration_ms": 128.5,
  "requests_by_method": {
    "GET": 856,
    "POST": 280,
    "PATCH": 95,
    "DELETE": 16
  },
  "requests_by_action": {
    "list_runs": 320,
    "get_run": 250,
    "create_run": 150,
    "update_run": 85
  },
  "top_users": [
    {"email": "app@company.com", "count": 890},
    {"email": "admin@company.com", "count": 245}
  ],
  "period_hours": 24,
  "user_filter": "admin@company.com"
}
```

### **API Key Management (Admin)**

#### **Toggle API Key Active Status**
```http
PATCH /api/v1/api-keys/{api_key_id}/toggle
X-API-Key: {ADMIN_KEY}
```

Enable or disable an API key without deleting it.

**Response:**
```json
{
  "id": 5,
  "name": "Production Application Key",
  "role": "user",
  "is_active": false,
  "created_at": "2025-10-03T10:00:00Z"
}
```

---

## **Automated State Management**

The API implements state management using SQLAlchemy 2.0 event handlers to automatically maintain data consistency.

### **Features**

#### **1. Parent Run Status Propagation**

When any step run's status changes, the parent process run's status is **automatically recalculated** based on all step statuses:

  - **Failed** - If any step has failed (highest priority)
  - **Cancelled** - If any step is cancelled (takes precedence over running/completed)
  - **Running** - If any step is currently running (and none are failed/cancelled)
  - **Completed** - If all required steps are successful (optional steps do not block completion)
  - **Pending** - Initial state (no steps started yet, or only optional steps)

**Status Calculation Priority Order:**

1. If the run itself is explicitly cancelled, keep it cancelled
2. If any step is failed, the run is **failed**
3. If any step is cancelled, the run is **cancelled**
4. If any step is running, the run is **running**
5. If all required steps are successful (SUCCESS or OPTIONAL), the run is **completed**
6. If any step is pending, the run is **running**
7. Otherwise, the run is **pending**

**Notes:**
- "Cancelled" steps block completion and take precedence over running/completed.
- "Failed" has the highest priority.
- "Optional" steps do not block completion.

**How it works:**
```mermaid
sequenceDiagram
    participant Client
    participant API
    participant EventHandler
    participant Database
    
    Client->>API: PATCH /step-runs/123 {status: "failed"}
    API->>Database: Update step_run.status
    Database->>EventHandler: before_commit event
    EventHandler->>Database: Query all step statuses for parent run
    EventHandler->>Database: Recalculate and update run.status
    Database->>Client: Return updated step_run

  Note over EventHandler: Parent status automatically updated!
  Note over EventHandler: Cancelled steps set run to cancelled, failed steps set run to failed.
  Note over EventHandler: Timestamps are automatically managed!
```

#### **2. Process Run Timestamp Automation**

Process run timestamps (`started_at` and `finished_at`) are **automatically managed** based on status transitions:

**Timestamp Rules:**
- **`started_at`** - Set when transitioning from PENDING to RUNNING
- **`finished_at`** - Set when transitioning to terminal states (COMPLETED, FAILED, CANCELLED)
- **`finished_at`** - Cleared when transitioning from terminal back to non-terminal states

**Terminal States:** COMPLETED, FAILED, CANCELLED  
**Non-Terminal States:** PENDING, RUNNING

**Example Flow:**
```
PENDING → RUNNING     (started_at = now, finished_at = null)
RUNNING → COMPLETED   (started_at unchanged, finished_at = now)
COMPLETED → RUNNING   (started_at unchanged, finished_at = null)
RUNNING → FAILED      (started_at unchanged, finished_at = now)
```

#### **3. Step Index Auto-Population**

When creating step runs, the `step_index` field is **automatically populated** from the related process step's index:

```json
// Client sends (no step_index required)
{
  "run_id": 42,
  "step_id": 5,
  "status": "pending"
}

// Database receives (step_index auto-populated)
{
  "run_id": 42,
  "step_id": 5,
  "step_index": 3,  // ← Automatically set from ProcessStep.index
  "status": "pending"
}
```

**Implementation:**
- Uses SQLAlchemy `before_insert` event handler
- Queries related `ProcessStep` to retrieve the correct index
- Ensures step runs maintain proper ordering without manual tracking

**Event Lifecycle:**
1. Client makes API request (create/update step run)
2. API validates and prepares database changes
3. **Before Insert** - step_index is auto-populated
4. Database flush occurs
5. **Before Commit** - parent run status is recalculated (using in-memory identity map)
6. Transaction commits with all changes
7. Client receives response with auto-updated data

---

## **Configuration & Environment**

### **Environment Variables**

Create a `.env` file in your project root:

```bash
# Database Configuration
DATABASE_URL=mssql+pyodbc://username:password@server/database?driver=ODBC+Driver+17+for+SQL+Server

# Application Configuration
DEBUG=false
API_V1_PREFIX=/api/v1

# CORS Configuration
CORS_ORIGINS=["http://localhost:3000","https://dashboard.company.com"]

```

### **Spiff Arena Event Stream**

The API receives Spiff Arena's event stream on a TCP port and sets step status from it (see *Step status from Spiff* above). The listener starts with the API when `SPIFF_EVENTS_ENABLED=true` and is off by default. Every event is stored in `spiff_event` and applied in the same transaction before it is acknowledged; an event that cannot be stored (e.g. the database is down) is not acknowledged, the connection is closed and Spiff sends it again. An event that is stored but cannot be applied keeps the error in `spiff_event.error`. Events are applied one at a time, and the status functions hold a process-wide lock, so the API must run with **one uvicorn worker** (or the listener in its own single process).

| Variable | Default | Meaning |
| --- | --- | --- |
| `SPIFF_EVENTS_ENABLED` | `false` | Start the listener |
| `SPIFF_EVENTS_HOST` | `0.0.0.0` | Address the listener binds |
| `SPIFF_EVENTS_PORT` | `9020` | TCP port |
| `SPIFF_EVENTS_ALLOWED_HOSTS` | `[]` | Host names or IPs allowed to connect (JSON array). Empty allows any container on the network |
| `SPIFF_EVENTS_BUFFER_SIZE` | `2000` | Events also kept in memory for `GET /api/v1/admin/spiff-events` |
| `SPIFF_EVENTS_CAPTURE_FILE` | unset | JSONL file every event is appended to |
| `SPIFF_EVENTS_RETENTION_DAYS` | `90` | Days events are kept in `spiff_event` (0 = forever); cleaned by the reconciliation job |
| `SPIFF_RECONCILE_INTERVAL_SECONDS` | `300` | Reconcile runs with open steps against `task-info` (shortly after start-up, then at this interval; 0 = off; needs `SPIFF_URL`) |
| `SPIFF_RECONCILE_BATCH_SIZE` | `200` | Runs per reconciliation round, least recently changed first |

Point Spiff's backend at the API container on a Docker network only they share:

```yaml
SPIFFWORKFLOW_BACKEND_EVENT_STREAM_HOST: "<api container name>"
SPIFFWORKFLOW_BACKEND_EVENT_STREAM_PORT: "9020"
SPIFFWORKFLOW_BACKEND_EVENT_STREAM_ACK_ENABLED: "true"
```

With `ACK_ENABLED`, Spiff opens with the line `SPIFF-ANALYTICS/2`, the listener answers `READY`, and every event is acknowledged with `ACK <id>` in order (`NACK <reason>` for a line that is not a JSON object with an id; Spiff drops it). Spiff resends events that were not acknowledged. Without it, events lost while the listener is down are not resent; the reconciliation job catches up.

Read the latest events with an admin key:

- `GET /api/v1/admin/spiff-events?process_instance_id=&after_seq=&limit=&include_raw=` returns the listener's counters and the events in the in-memory buffer, oldest first. 404 when the listener is disabled.
- `DELETE /api/v1/admin/spiff-events` empties the buffer (not `spiff_event`).

The port is not published; only containers on the same Docker network can connect.

### **Notifications**

The API mails the person who gets a task, with a link to the run in the portal (`<WORKFLOW_APP_URL>/?run=<run_id>`, never Spiff) and at most process, step, case number and deadline (no CPR, no child's name). `app/services/notifications.py`, migration `0007`.

- **Events**: `step_ready` (a step became `action_required`, written in the same transaction as the status), `run_started` (to participants whose task is not ready yet), `due_soon` (at most `offset_days` days to the step's deadline, default 1), `overdue` (deadline passed while the step waits), `run_completed` (Spiff reported "Workflow completed").
- **Rules** (`notification_rule`) per process and optionally one step: `recipients` is `assignees` (active participants with `act` on that step, the same as the `my_tasks` filter; an unassigned step mails no one), `run_starter` (`process_run.started_by`) or `address`. `case_worker` is rejected (case principals have no role yet). A new process gets `step_ready` → `assignees`; migration `0007` adds it to existing processes.
- **Outbox** (`notification_outbox`): one row per recipient with a unique `dedup_key` (`event:run:step_run:type:recipient`, plus the deadline date for deadlines), so each message is written once; a status change that rolls back writes no mail. It is also the log of sent messages.
- **Sender**: a background job sends pending rows with `smtplib` every `NOTIFY_SEND_INTERVAL_SECONDS`. A person's address is `<az-ident>@NOTIFY_EMAIL_DOMAIN`; a group's is its row in `group_mailbox`. Without an address the row fails at once with the reason. SMTP errors are retried after `NOTIFY_RETRY_BASE_SECONDS` · 2^(attempt−1) until `NOTIFY_MAX_ATTEMPTS`, then the row is `failed`. Rows are claimed with a conditional update, so two senders never send the same row. A failed mail never changes status in Spiff or the API.
- **Deadline job**: daily at `NOTIFY_DEADLINE_TIME` (Danish time), and at start-up if that time has passed today.
- **Admin** (admin key): `GET`/`PUT /api/v2/admin/processes/{id}/notification-rules` (PUT replaces the list), `GET /api/v2/admin/notifications?status=&run_id=&event=&limit=&offset=`, `POST /api/v2/admin/notifications/{id}/resend` (failed rows only), `GET`/`PUT /api/v2/admin/group-mailboxes`, `DELETE /api/v2/admin/group-mailboxes/{group_key}`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `NOTIFICATIONS_ENABLED` | `false` | Write to the outbox and run the sender and deadline job |
| `MAIL_SENDER` | unset | From address |
| `SMTP_SERVER` / `SMTP_PORT` | unset / `25` | SMTP server (plain SMTP, as the RPA processes) |
| `NOTIFY_REDIRECT_TO` | unset | Send every mail to this address instead; the body names the real recipient (dev/test) |
| `NOTIFY_EMAIL_DOMAIN` | unset | Domain for `<az-ident>@<domain>`; unset = a person's address cannot be found |
| `NOTIFY_SEND_INTERVAL_SECONDS` | `30` | How often the sender runs |
| `NOTIFY_MAX_ATTEMPTS` | `5` | Attempts before a row is `failed` |
| `NOTIFY_RETRY_BASE_SECONDS` | `60` | First retry delay; doubles per attempt |
| `NOTIFY_DEADLINE_TIME` | `07:00` | Time of the daily deadline job (Europe/Copenhagen) |

### **Docker Environment**

For Docker deployments, use environment variables:

```yaml
# docker-compose.yml
version: '3.8'
services:
  api:
    build: .
    environment:
      - DATABASE_URL=mssql+pyodbc://sa:YourPassword@db/ProcessDashboard?driver=ODBC+Driver+18+for+SQL+Server
      - DEBUG=false
      - CORS_ORIGINS=["http://localhost:3000"]
    ports:
      - "8000:8000"
    depends_on:
      - db
    restart: unless-stopped
    
  db:
    image: mcr.microsoft.com/mssql/server:2022-latest
    environment:
      - SA_PASSWORD=YourPassword123!
      - ACCEPT_EULA=Y
    ports:
      - "1433:1433"
```

---

## **Development & Deployment**

### **Local Development Setup**

```bash
# Clone repository
git clone https://github.com/AAK-MBU/Process_Dashboard_API.git
cd Process_Dashboard_API

# Setup virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# Install dependencies with uv
uv sync

# Setup environment
cp .env.example .env
# Edit .env with your configuration

# Initialize database
python scripts/migrate_db.py

# Start development server
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### **Production Deployment**

#### **Prerequisites**
- **Docker** & **Docker Compose**
- **SQL Server** (2019+ recommended)
- **SSL Certificate** (for HTTPS)
- **Load Balancer** (for high availability)

#### **Database Setup**
```sql
-- Create database
CREATE DATABASE ProcessDashboard;

-- Create application user
CREATE LOGIN process_api WITH PASSWORD = 'SecurePassword123!';
USE ProcessDashboard;
CREATE USER process_api FOR LOGIN process_api;
EXEC sp_addrolemember 'db_datareader', 'process_api';
EXEC sp_addrolemember 'db_datawriter', 'process_api';
EXEC sp_addrolemember 'db_ddladmin', 'process_api';
```

#### **Initial Admin Setup**
```bash
# Create first admin API key
docker exec -it process-dashboard-api python -c "
from app.database import get_session
from app.models import ApiKey

session = next(get_session())
admin_key = ApiKey.create_key(
    name='Initial Admin Key',
    description='Bootstrap admin key for initial setup',
    role='admin'
)
session.add(admin_key)
session.commit()
print(f'Admin Key: {admin_key.key}')
"
```

---

## **Pagination**

### **Overview**

All list endpoints support standardized pagination using the `page` and `size` query parameters. The API returns pagination metadata in both the response body and HTTP headers.

### **Paginated Endpoints**

The following endpoints support pagination:

- `GET /api/v1/processes/` - List all processes
- `GET /api/v1/runs/` - List all process runs
- `GET /api/v1/runs/overview` - List runs as flat table rows
- `GET /api/v1/admin/api-keys/` - List all API keys (admin only)

### **Query Parameters**

| Parameter | Type | Default | Maximum | Description |
|-----------|------|---------|---------|-------------|
| `page` | integer | 1 | - | Page number (1-indexed) |
| `size` | integer | 50 | 100 | Number of items per page |

### **Response Format**

All paginated endpoints return a consistent response structure:

```json
{
  "items": [
    {
      "id": 1,
      "...": "..."
    }
  ],
  "total": 150,
  "page": 1,
  "size": 50,
  "pages": 3
}
```

**Fields:**
- `items` - Array of data objects for the current page
- `total` - Total number of records matching the query
- `page` - Current page number
- `size` - Number of items per page
- `pages` - Total number of pages available

### **Response Headers**

#### **Link Header (RFC 8288)**

The `Link` header provides navigation URLs for pagination:

```
Link: <http://api/v1/resource?page=1&size=50>; rel="first",
      <http://api/v1/resource?page=5&size=50>; rel="last",
      <http://api/v1/resource?page=1&size=50>; rel="prev",
      <http://api/v1/resource?page=3&size=50>; rel="next"
```

**Relations:**
- `first` - URL to the first page
- `last` - URL to the last page
- `prev` - URL to the previous page (omitted if on first page)
- `next` - URL to the next page (omitted if on last page)

**Note:** The Link header preserves all query parameters (filters, sorting, etc.) for easy navigation.

#### **Custom Headers**

Additional headers provide quick access to pagination metadata:

| Header | Description | Example |
|--------|-------------|---------|
| `X-Total-Count` | Total number of records | `150` |
| `X-Page` | Current page number | `2` |
| `X-Page-Size` | Items per page | `50` |
| `X-Total-Pages` | Total number of pages | `3` |

### **Usage Examples**

#### **Basic Pagination**

```http
GET /api/v1/processes/?page=1&size=25
X-API-Key: {API_KEY}
```

#### **With Filters and Sorting**

```http
GET /api/v1/runs/?page=2&size=10&process_id=1&order_by=created_at&sort_direction=desc
X-API-Key: {API_KEY}
```

---

## **Monitoring & Observability**

### **Health Checks**

```http
GET /health
```

**Response:**
```json
{
  "status": "healthy",
  "timestamp": "2025-10-03T10:30:00Z",
  "version": "1.0.0",
  "database": "connected",
  "uptime": "7d 12h 30m"
}
```

### **System Information**

```http
GET /
```

**Response:**
```json
{
  "name": "Process Dashboard API",
  "version": "1.0.0",
  "description": "Enterprise process monitoring and management API",
  "environment": "production",
  "features": [
    "api_key_authentication",
    "role_based_access",
    "step_rerun_system",
    "metadata_filtering"
  ]
}
```

### **Usage Analytics**

```http
GET /api/v1/auth/usage-stats
X-API-Key: {API_KEY}
```

**Response:**
```json
{
  "key_id": 5,
  "usage_count": 1247,
  "last_used_at": "2025-10-03T10:29:45Z",
  "daily_usage": 156,
  "weekly_usage": 892,
  "top_endpoints": [
    {"endpoint": "/api/v1/runs/", "count": 45},
    {"endpoint": "/api/v1/processes/", "count": 12}
  ]
}
```

---

## **Troubleshooting**

### **Common Issues**

#### **Database Connection Issues**

```bash
# Test database connectivity
docker exec -it process-dashboard-api python -c "
from app.database import engine
try:
    engine.connect()
    print('Database connection successful')
except Exception as e:
    print(f'Database connection failed: {e}')
"
```

**Solutions:**
- Verify connection string format
- Check SQL Server authentication mode
- Ensure ODBC driver 18+ is installed
- Verify network connectivity and firewall rules

#### **API Key Authentication Errors**

```json
{
  "detail": "Invalid or expired API key"
}
```

**Debugging Steps:**
1. Verify key format starts with `pd_`
2. Check key expiration date with `/api/v1/auth/verify`
3. Verify key is active in database
4. Check rate limiting status

#### **Migration Issues**

```bash
# Manual migration execution
docker exec -it process-dashboard-api python scripts/migrate_db.py

# Add role support to existing installation
docker exec -it process-dashboard-api python scripts/add_api_key_roles.py
```

**Common Fixes:**
- Ensure database user has DDL permissions
- Check for table name conflicts
- Verify SQL Server compatibility mode

### **Error Response Format**

```json
{
  "detail": "Descriptive error message",
  "status_code": 400,
  "error_type": "validation_error",
  "timestamp": "2025-10-03T10:30:00Z"
}
```

### **Common Status Codes**
- **200** - Success
- **201** - Created
- **400** - Bad Request / Validation Error
- **401** - Invalid or Missing API Key
- **403** - Insufficient Permissions (Wrong Role)
- **404** - Resource Not Found
- **422** - Unprocessable Entity
- **429** - Rate Limited
- **500** - Internal Server Error

---

## **Security Best Practices**

### **API Key Management**

1. **Storage Security**
   - Never log full API keys
   - Use secure key management systems
   - Implement key escrow for critical operations

2. **Access Control**
   - Follow principle of least privilege
   - Separate admin and user keys by function
   - Regular access reviews and audits

### **Network Security**

1. **HTTPS Only**
   - Force SSL/TLS encryption
   - Use HSTS headers
   - Implement certificate pinning

---

## **API Documentation**

### **Interactive Documentation**

When the server is running, access:

- **Swagger UI**: `http://localhost:8000/docs`
- **ReDoc**: `http://localhost:8000/redoc`
- **OpenAPI Schema**: `http://localhost:8000/openapi.json`

### **Advanced Filtering Examples**

#### **Metadata Filtering**
```http
# Filter by custom metadata fields
# Multiple filters: same field = OR, different fields = AND
GET /api/v1/runs/?meta_filter=department:Sales&meta_filter=priority:high&meta_filter=region:EMEA
X-API-Key: {API_KEY}

# Example: Filter by multiple values for the same field (OR logic)
GET /api/v1/runs/?meta_filter=department:Sales&meta_filter=department:Marketing
X-API-Key: {API_KEY}

# Example: Combining OR and AND logic
# This returns: (clinic=Viby OR clinic=Møllevang) AND name=Alma Hansen
GET /api/v1/runs/?meta_filter=clinic:Viby&meta_filter=clinic:Møllevang&meta_filter=name:Alma Hansen
X-API-Key: {API_KEY}

# Values can contain commas
GET /api/v1/runs/?meta_filter=company:Acme, Inc&meta_filter=status:active
X-API-Key: {API_KEY}
```

#### **Date Range Filtering**
```http
# Filter by time periods
GET /api/v1/runs/?created_after=2025-10-01T00:00:00Z&created_before=2025-10-31T23:59:59Z
X-API-Key: {API_KEY}
```

#### **Failed Step Filtering**
```http
# Show all runs that failed at a specific step
GET /api/v1/runs/?process_id=1&failed_at=3
X-API-Key: {API_KEY}
```

#### **Filter Metadata Discovery**
```http
# Get complete filter metadata (fields + values) for a process
GET /api/v1/processes/{process_id}/filter-metadata
X-API-Key: {API_KEY}
```

---

## **Version Management**

### **Current Version**

The project uses semantic versioning (MAJOR.MINOR.PATCH) with centralized version management.

**Version Location:** `pyproject.toml` (single source of truth)

### **Update Version**

Use the Python script to update version across all project files:

```bash
# Bump patch version (1.0.0 -> 1.0.1)
python scripts/update_version.py patch

# Bump minor version (1.0.0 -> 1.1.0)
python scripts/update_version.py minor

# Bump major version (1.0.0 -> 2.0.0)
python scripts/update_version.py major

# Set specific version
python scripts/update_version.py 2.1.0
```

**Updated Files:**
- `pyproject.toml` - Project metadata
- `.env.example` - Environment template
- `Dockerfile` - Container configuration

---

## **Support & Resources**

### **Documentation Links**
- **API Reference**: [Interactive Docs](http://localhost:8000/docs)

### **Development Resources**
- **FastAPI Documentation**: https://fastapi.tiangolo.com/
- **SQLModel Guide**: https://sqlmodel.tiangolo.com/
- **Docker Best Practices**: https://docs.docker.com/develop/best-practices/

---

## **License**

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

---
