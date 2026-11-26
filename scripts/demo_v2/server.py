"""Lokal demo-side for datastyringen i /api/v2.

Starter API'et mod en ny, midlertidig SQLite-database, seeder demo-scenariet fra
``scripts/seed_v2_demo.py``, opretter en user-nøgle og serverer en side, hvor man vælger
en testbruger og ser de kørsler, ``GET /api/v2/runs/overview`` returnerer for brugerens
``X-AZ-Ident`` (demoen slår ``V2_ALLOW_PLAIN_AZ_IDENT`` til og bruger en bff-nøgle). Ved siden af vises facit fra ``expected_visibility()``.

Siden og API'et kører på samme port, så siden kalder det rigtige API uden CORS. Rør aldrig
en rigtig database: ``DATABASE_URL`` sættes altid til en midlertidig fil.

    uv run python scripts/demo_v2/server.py              # http://127.0.0.1:5175
    uv run python scripts/demo_v2/server.py --port 8080
"""

import argparse
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

# Skal sættes før app importeres, fordi databasemotoren oprettes ved import.
_DB_FILE = Path(tempfile.mkdtemp(prefix="pda-demo-v2-")) / "demo.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"
# Siden sender X-AZ-Ident i stedet for en signeret assertion.
os.environ["V2_ALLOW_PLAIN_AZ_IDENT"] = "1"
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from sqlmodel import Session, select  # noqa: E402

from app.db.database import create_db_and_tables, engine  # noqa: E402
from app.main import app as api_app  # noqa: E402
from app.models import ApiKeyCreate, ProcessStep  # noqa: E402
from app.models.events import register_events  # noqa: E402
from app.services.auth_service import AuthService  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("seed_v2_demo", ROOT / "scripts" / "seed_v2_demo.py")
seed_v2_demo = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed_v2_demo)


def prepare() -> dict:
    """Opret tabeller, seed scenariet og byg de data, siden skal bruge ud over API'et."""
    create_db_and_tables()
    register_events()
    with Session(engine) as db:
        seed_v2_demo.seed(db)
        key = AuthService(db).create_api_key(ApiKeyCreate(name="demo-v2", role="bff")).key
        steps = db.exec(select(ProcessStep)).all()
        step_names = {step.id: step.name for step in steps}

    roles = {}
    for persona in seed_v2_demo.PERSONAS:
        if persona.startswith("Skoleleder"):
            unit = next(u for u, p in seed_v2_demo.UNIT_LEADER.items() if p == persona)
            roles[persona] = f"Sagsadgang til sager på {unit}"
        elif persona.startswith("AF-medarbejder"):
            group = next(g for g, p in seed_v2_demo.AF_STAFF.items() if p == persona)
            units = ", ".join(seed_v2_demo.AF_GROUPS[group])
            roles[persona] = f"Sagsadgang til {group} ({units})"
        else:
            roles[persona] = "Ingen sagsadgang, kun tildelte steps"

    return {
        "apiKey": key,
        "personas": [
            {"name": name, "az": az, "role": roles[name]}
            for name, az in seed_v2_demo.PERSONAS.items()
        ],
        "expected": seed_v2_demo.expected_visibility(),
        "runs": [
            {
                "case": run.case_number,
                "unit": run.unit,
                "afGroup": run.af_group,
                "process": run.process,
                "pupil": run.pupil,
                "assignments": [{"step": s, "persona": p} for s, p in run.assignments],
            }
            for run in seed_v2_demo.plan()
        ],
        "stepNames": step_names,
    }


def build_app(data: dict) -> FastAPI:
    """Siden på ``/`` og hele API'et monteret ved siden af."""
    page = (HERE / "index.html").read_text(encoding="utf-8")
    page = page.replace("/*__DEMO_DATA__*/null", json.dumps(data, ensure_ascii=False))

    demo = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @demo.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> str:
        return page

    demo.mount("/", api_app)
    return demo


def main() -> None:
    parser = argparse.ArgumentParser(description="Lokal demo-side for /api/v2.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5175)
    args = parser.parse_args()

    data = prepare()
    print(f"\nDemo-database: {_DB_FILE}")
    print(f"Åbn http://{args.host}:{args.port}\n")
    uvicorn.run(build_app(data), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
