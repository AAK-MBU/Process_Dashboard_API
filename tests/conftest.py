"""Fælles fixtures. Testene kører mod en midlertidig SQLite-fil i stedet for SQL Server.

``DATABASE_URL`` skal sættes, før ``app`` importeres, fordi databasemotoren oprettes
ved import. Hver SQL-sætning, testene udfører, oversættes desuden til SQL Server-dialekten
og parses som T-SQL (``tests/mssql_check.py``), så syntaks, SQL Server afviser, fanges.
"""

import os
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

_DB_FILE = os.path.join(tempfile.mkdtemp(prefix="pda-tests-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"
os.environ.setdefault("ACTION_REF_SECRET", "test-action-ref-secret")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import mock_spiff.app as mock_spiff_app  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jose import jwt  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlmodel import Session, SQLModel  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.database import engine  # noqa: E402
from app.integrations.spiff import SpiffClient, get_spiff_client  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    ApiKeyCreate,
    CasePrincipal,
    MockSecurityGroupMember,
    PrincipalType,
    Process,
    ProcessRun,
    ProcessRunCreate,
    ProcessRunParticipant,
    ProcessStep,
)
from app.services.auth_service import AuthService  # noqa: E402
from app.services.run_service import ProcessRunService  # noqa: E402
from tests.mssql_check import assert_mssql_compatible  # noqa: E402

# --- ES256-nøglepar til X-User-Assertion ---------------------------------------------

_PRIVATE_KEY = ec.generate_private_key(ec.SECP256R1())
PRIVATE_PEM = _PRIVATE_KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
PUBLIC_PEM = (
    _PRIVATE_KEY.public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)
settings.BFF_ASSERTION_PUBLIC_KEY = PUBLIC_PEM
settings.ACTION_REF_SECRET = os.environ["ACTION_REF_SECRET"]


def assertion(
    sub: str,
    *,
    iss: str = "pov-bff",
    aud: str = "pov-api-v2",
    lifetime: int = 30,
    iat_offset: int = 0,
    key: str = PRIVATE_PEM,
    algorithm: str = "ES256",
) -> str:
    """En BFF-assertion for ``sub``, signeret med testnøglen."""
    now = int(time.time()) + iat_offset
    claims = {
        "iss": iss,
        "aud": aud,
        "sub": sub,
        "iat": now,
        "exp": now + lifetime,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, key, algorithm=algorithm)


@event.listens_for(engine, "connect")
def _fast_sqlite(dbapi_connection, connection_record):
    """Testdatabasen behøver ikke overleve et nedbrud; det gør seedet i test hurtigt."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA synchronous=OFF")
    cursor.execute("PRAGMA journal_mode=MEMORY")
    cursor.close()


# --- SQL Server-tjek af alle sætninger -----------------------------------------------


@event.listens_for(engine, "before_execute")
def _check_mssql(conn, clauseelement, multiparams, params, execution_options):
    assert_mssql_compatible(clauseelement)


# --- Mock-Spiff ----------------------------------------------------------------------


@pytest.fixture()
def spiff() -> Iterator[SpiffClient]:
    """En SpiffClient mod mock-Spiff (in-process), sat ind som API'ets Spiff-klient."""
    mock_spiff_app.reset()
    client = SpiffClient("http://mock-spiff", http=TestClient(mock_spiff_app.app))
    app.dependency_overrides[get_spiff_client] = lambda: client
    yield client
    app.dependency_overrides.pop(get_spiff_client, None)


# --- Database og klient ----------------------------------------------------------------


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
    """En admin-, en user- og en bff-nøgle."""
    auth = AuthService(session)
    return {
        role: auth.create_api_key(ApiKeyCreate(name=role, role=role)).key
        for role in ("admin", "user", "bff")
    }


def headers(key: str, az: str | None = None) -> dict[str, str]:
    """Nøgle og, hvis ``az`` er givet, en gyldig assertion for brugeren."""
    result = {"X-API-Key": key}
    if az is not None:
        result["X-User-Assertion"] = assertion(az.lower())
    return result


@pytest.fixture()
def user(keys):
    """``user("az1")`` → headere for et brugerkald via BFF-nøglen."""
    return lambda az: headers(keys["bff"], az)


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

    def run(self, entity: str, case: str | None = None, meta: dict | None = None) -> int:
        run = ProcessRunService(self.db).create_run_with_steps(
            ProcessRunCreate(entity_id=entity, process_id=self.process.id, meta=meta or {})
        )
        if case:
            run.case_system = "sbsys"
            run.case_id = case
            self.db.add(run)
            self.db.commit()
        return run.id

    def case_access(self, az: str, case: str) -> None:
        self.db.add(
            CasePrincipal(
                case_system="sbsys",
                case_id=case,
                principal_type=PrincipalType.USER,
                principal=az.lower(),
            )
        )
        self.db.commit()

    def case_group(self, group: str, case: str) -> None:
        """Sikkerhedsgruppen ``group`` står på sagen."""
        self.db.add(
            CasePrincipal(
                case_system="sbsys",
                case_id=case,
                principal_type=PrincipalType.GROUP,
                principal=group,
            )
        )
        self.db.commit()

    def member(self, az: str, *groups: str) -> None:
        """az-identet er medlem af grupperne i gruppeopslagets testdata."""
        for group in groups:
            self.db.add(MockSecurityGroupMember(group_key=group, az_ident=az.lower()))
        self.db.commit()

    def participant(
        self,
        run_id: int,
        az: str,
        step_id: int | None = None,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        principal_type: PrincipalType = PrincipalType.USER,
    ) -> None:
        self.db.add(
            ProcessRunParticipant(
                run_id=run_id,
                principal_type=principal_type,
                principal=az.lower() if principal_type == PrincipalType.USER else az,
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
