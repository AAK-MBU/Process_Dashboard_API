"""Adgang via sikkerhedsgrupper, gruppeopslag ved login og opdatering af sagens principaler."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.core.config import settings
from app.integrations.case_system import CaseSystemError, TestDataCaseSystemClient
from app.integrations.group_directory import GroupDirectoryError, TestDataGroupDirectory
from app.models import (
    Case,
    CasePrincipal,
    MockCaseSystemCase,
    PrincipalType,
    UserGroupCache,
)
from app.services.group_service import last_daily_expiry
from tests.conftest import headers

OVERVIEW = "/api/v2/runs/overview"


def _ids(response) -> set[int]:
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


def _known_case(session, case_id: str, users=(), groups=()) -> None:
    """En sag, API'et kender, med samme principaler i sagssystemets testdata."""
    session.add(
        MockCaseSystemCase(
            case_system="sbsys",
            case_id=case_id,
            case_number=f"N-{case_id}",
            enhed="Skole X",
            access=list(users),
            groups=list(groups),
        )
    )
    session.add(
        Case(
            case_system="sbsys",
            case_id=case_id,
            case_number=f"N-{case_id}",
            enhed="Skole X",
            principals_synced_at=datetime(2026, 1, 1),
        )
    )
    for az in users:
        session.add(
            CasePrincipal(
                case_system="sbsys",
                case_id=case_id,
                principal_type=PrincipalType.USER,
                principal=az,
            )
        )
    for group in groups:
        session.add(
            CasePrincipal(
                case_system="sbsys",
                case_id=case_id,
                principal_type=PrincipalType.GROUP,
                principal=group,
            )
        )
    session.commit()


def _set_mock_principals(session, case_id: str, users=(), groups=()) -> None:
    row = session.get(MockCaseSystemCase, ("sbsys", case_id))
    row.access = list(users)
    row.groups = list(groups)
    session.add(row)
    session.commit()


# --- Adgang via grupper ----------------------------------------------------------------


def test_case_access_via_group(client, user, world):
    visible = world.run("e1", case="S-1")
    world.run("e2", case="S-2")
    world.case_group("sg-1", "S-1")
    world.member("az1", "sg-1")

    response = client.get(OVERVIEW, headers=user("az1"))
    assert _ids(response) == {visible}
    assert response.json()["items"][0]["access"] == {"sources": ["case"]}
    assert _ids(client.get(OVERVIEW, headers=user("az2"))) == set()


def test_group_keys_are_compared_exactly(client, user, world):
    world.run("e1", case="S-1")
    world.case_group("SG-1", "S-1")
    world.member("az1", "sg-1")
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == set()


def test_participant_via_group(client, user, world):
    run = world.run("e1")
    world.participant(run, "sg-puf", principal_type=PrincipalType.GROUP)
    world.member("az2", "sg-puf")
    response = client.get(OVERVIEW, headers=user("az2"))
    assert _ids(response) == {run}
    assert response.json()["items"][0]["access"] == {"sources": ["participant"]}


def test_group_participant_respects_validity(client, user, world):
    run = world.run("e1")
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    world.participant(run, "sg-puf", principal_type=PrincipalType.GROUP, valid_to=past)
    world.member("az2", "sg-puf")
    assert _ids(client.get(OVERVIEW, headers=user("az2"))) == set()


def test_admin_adds_group_participant(client, keys, world, user):
    run = world.run("e1")
    world.member("az3", "sg-x")
    admin = headers(keys["admin"])
    created = client.post(
        f"/api/v2/runs/{run}/participants",
        json={"principal_type": "group", "principal": " sg-x "},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    assert (created.json()["principal_type"], created.json()["principal"]) == ("group", "sg-x")
    assert _ids(client.get(OVERVIEW, headers=user("az3"))) == {run}


def test_me_access_lists_groups(client, user, world):
    world.run("e1", case="S-1")
    world.case_group("sg-1", "S-1")
    world.member("az1", "sg-1", "sg-2")
    body = client.get("/api/v2/me/access", headers=user("az1")).json()
    assert body["groups"] == ["sg-1", "sg-2"]
    assert body["cases"] == [{"case_system": "sbsys", "case_id": "S-1"}]
    assert body["visible_run_count"] == 1


# --- Gruppeopslag: login, cache og udløb -----------------------------------------------


def test_groups_hold_until_next_login(client, user, world):
    run = world.run("e1", case="S-1")
    world.case_group("sg-1", "S-1")

    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == set()  # opslag: ingen grupper
    world.member("az1", "sg-1")
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == set()  # cachen gælder

    login = client.post("/api/v2/me/login", headers=user("az1"))
    assert login.status_code == 200, login.text
    assert login.json() == {"az_ident": "az1", "groups": ["sg-1"], "group_lookup_failed": False}
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {run}


def test_groups_expire_every_night(client, user, world, session):
    run = world.run("e1", case="S-1")
    world.case_group("sg-1", "S-1")
    client.get(OVERVIEW, headers=user("az1"))
    world.member("az1", "sg-1")

    row = session.get(UserGroupCache, "az1")
    row.fetched_at = last_daily_expiry() - timedelta(minutes=1)
    session.add(row)
    session.commit()
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {run}


def test_failed_lookup_fails_closed(client, user, world, monkeypatch):
    group_run = world.run("e1", case="S-1")
    own_run = world.run("e2", case="S-2")
    world.case_group("sg-1", "S-1")
    world.case_access("az1", "S-2")
    world.member("az1", "sg-1")
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {group_run, own_run}

    def boom(self, az_ident):
        raise GroupDirectoryError("down")

    monkeypatch.setattr(TestDataGroupDirectory, "get_groups", boom)
    login = client.post("/api/v2/me/login", headers=user("az1")).json()
    assert login == {"az_ident": "az1", "groups": [], "group_lookup_failed": True}
    # Gemte grupper er fjernet, og nye opslag fejler: kun personlig adgang.
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {own_run}


@pytest.mark.parametrize(
    "now_utc,expected_utc",
    [
        # Vintertid (UTC+1): lokal midnat = 23:00 UTC dagen før.
        (datetime(2026, 12, 14, 12, 0), datetime(2026, 12, 13, 23, 0)),
        (datetime(2026, 12, 14, 22, 59), datetime(2026, 12, 13, 23, 0)),
        (datetime(2026, 12, 14, 23, 0), datetime(2026, 12, 14, 23, 0)),
        # Sommertid (UTC+2): lokal midnat = 22:00 UTC dagen før.
        (datetime(2026, 7, 1, 8, 0), datetime(2026, 6, 30, 22, 0)),
    ],
)
def test_last_daily_expiry(now_utc, expected_utc):
    assert last_daily_expiry(now_utc) == expected_utc


# --- Sagens principaler hentes igen ved tilgang ----------------------------------------


def test_case_page_refreshes_principals(client, user, world, session):
    _known_case(session, "7001", users=["az1"])
    world.run("e1", case="7001")
    assert client.put("/api/v2/cases/sbsys/7001", headers=user("az1")).status_code == 200

    _set_mock_principals(session, "7001", users=["az2"], groups=["sg-9"])
    assert client.put("/api/v2/cases/sbsys/7001", headers=user("az1")).status_code == 404
    session.expire_all()
    rows = session.exec(select(CasePrincipal).where(CasePrincipal.case_id == "7001")).all()
    assert sorted((r.principal_type.value, r.principal) for r in rows) == [
        ("group", "sg-9"),
        ("user", "az2"),
    ]
    synced = session.exec(select(Case).where(Case.case_id == "7001")).one().principals_synced_at
    assert synced > datetime(2026, 1, 1)
    world.member("az3", "sg-9")
    assert client.put("/api/v2/cases/sbsys/7001", headers=user("az3")).status_code == 200


def test_run_detail_refreshes_principals(client, user, world, session):
    _known_case(session, "7002", users=["az1"])
    run = world.run("e1", case="7002")
    assert client.get(f"/api/v2/runs/{run}", headers=user("az1")).status_code == 200
    _set_mock_principals(session, "7002", users=[])
    assert client.get(f"/api/v2/runs/{run}", headers=user("az1")).status_code == 404


def test_lists_use_stored_principals(client, user, world, session):
    _known_case(session, "7003", users=["az1"])
    run = world.run("e1", case="7003")
    _set_mock_principals(session, "7003", users=[])
    assert _ids(client.get(OVERVIEW, headers=user("az1"))) == {run}


def test_max_age_skips_refresh(client, user, world, session, monkeypatch):
    monkeypatch.setattr(settings, "CASE_PRINCIPALS_MAX_AGE_SECONDS", 3600)
    _known_case(session, "7004", users=["az1"])
    case = session.exec(select(Case).where(Case.case_id == "7004")).one()
    case.principals_synced_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(case)
    session.commit()
    _set_mock_principals(session, "7004", users=[])
    assert client.put("/api/v2/cases/sbsys/7004", headers=user("az1")).status_code == 200


def test_case_gone_in_case_system_removes_access(client, user, world, session):
    _known_case(session, "7005", users=["az1"])
    session.delete(session.get(MockCaseSystemCase, ("sbsys", "7005")))
    session.commit()
    run = world.run("e1", case="7005")
    assert client.get(f"/api/v2/runs/{run}", headers=user("az1")).status_code == 404


def test_case_system_error_keeps_stored_principals(client, user, world, session, monkeypatch):
    _known_case(session, "7006", users=["az1"])

    def boom(self, case_id):
        raise CaseSystemError("down")

    monkeypatch.setattr(TestDataCaseSystemClient, "get_principals", boom)
    assert client.put("/api/v2/cases/sbsys/7006", headers=user("az1")).status_code == 200


def test_first_visit_via_group(client, user, world, session):
    session.add(
        MockCaseSystemCase(
            case_system="sbsys", case_id="7007", case_number="N-7007", groups=["sg-1"]
        )
    )
    session.commit()
    assert client.put("/api/v2/cases/sbsys/7007", headers=user("az1")).status_code == 404
    world.member("az2", "sg-1")
    assert client.put("/api/v2/cases/sbsys/7007", headers=user("az2")).status_code == 200


# --- Admin: gruppeopslagets testdata -----------------------------------------------------


def test_admin_mock_groups(client, keys):
    admin = headers(keys["admin"])
    put = client.put(
        "/api/v2/admin/mock-groups",
        json={"group_key": " sg-1 ", "members": ["AZ2", "az1", "az1"]},
        headers=admin,
    )
    assert put.json() == {"group_key": "sg-1", "members": ["az1", "az2"]}
    client.put(
        "/api/v2/admin/mock-groups", json={"group_key": "sg-1", "members": ["az3"]}, headers=admin
    )
    assert client.get("/api/v2/admin/mock-groups", headers=admin).json() == [
        {"group_key": "sg-1", "members": ["az3"]}
    ]
