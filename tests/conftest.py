"""Fælles fixtures. Testene kører mod en midlertidig SQLite-fil i stedet for SQL Server.

``DATABASE_URL`` skal sættes, før ``app`` importeres, fordi databasemotoren oprettes
ved import.
"""

import os
import tempfile
from collections.abc import Iterator
from datetime import datetime

import pytest

_DB_FILE = os.path.join(tempfile.mkdtemp(prefix="pda-tests-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"

from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import Session, SQLModel  # noqa: E402

from app.db.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    ApiKeyCreate,
    Process,
    ProcessRun,
    ProcessRunCase,
    ProcessRunParticipant,
    ProcessStep,
    SbsysCaseAccessMock,
)
from app.services.auth_service import AuthService  # noqa: E402
from app.services.run_service import ProcessRunService  # noqa: E402


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """En klient mod en tom database."""
    SQLModel.metadata.drop_all(engine)
    with TestClient(app) as test_client:  # lifespan opretter tabeller og events
        yield test_client


@pytest.fixture()
def session(client) -> Iterator[Session]:
    with Session(engine) as db:
        yield db


@pytest.fixture()
def keys(session) -> dict[str, str]:
    """En admin- og en user-nøgle."""
    auth = AuthService(session)
    admin = auth.create_api_key(ApiKeyCreate(name="admin", role="admin"))
    user = auth.create_api_key(ApiKeyCreate(name="user", role="user"))
    return {"admin": admin.key, "user": user.key}


def headers(key: str, az: str | None = None) -> dict[str, str]:
    result = {"X-API-Key": key}
    if az is not None:
        result["X-AZ-Ident"] = az
    return result


class World:
    """Hjælper til at bygge testdata direkte i databasen."""

    def __init__(self, db: Session):
        self.db = db
        process = Process(name="Godkendelsesflow")
        db.add(process)
        db.commit()
        db.refresh(process)
        self.process = process
        self.steps = []
        for index, name in enumerate(["Anmodning", "Godkendelse", "Journalisering"]):
            step = ProcessStep(index=index, name=name, process_id=process.id)
            db.add(step)
            self.steps.append(step)
        db.commit()
        for step in self.steps:
            db.refresh(step)

    def run(self, entity: str, case: str | None = None) -> int:
        from app.models import ProcessRunCreate

        run = ProcessRunService(self.db).create_run_with_steps(
            ProcessRunCreate(entity_id=entity, process_id=self.process.id)
        )
        if case:
            self.db.add(ProcessRunCase(run_id=run.id, sbsys_case_id=case))
            self.db.commit()
        return run.id

    def sbsys(self, az: str, case: str) -> None:
        self.db.add(SbsysCaseAccessMock(az_ident=az, sbsys_case_id=case))
        self.db.commit()

    def participant(
        self,
        run_id: int,
        az: str,
        step_id: int | None = None,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
    ) -> None:
        self.db.add(
            ProcessRunParticipant(
                run_id=run_id,
                az_ident=az,
                step_id=step_id,
                valid_from=valid_from,
                valid_to=valid_to,
            )
        )
        self.db.commit()

    def delete_run(self, run_id: int) -> None:
        run = self.db.get(ProcessRun, run_id)
        run.deleted_at = datetime(2026, 1, 1)
        self.db.add(run)
        self.db.commit()


@pytest.fixture()
def world(session) -> World:
    return World(session)
