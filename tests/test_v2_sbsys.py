"""SBSYS gennem api-sbsys-client: sagsdata, principaler og brugerens grupper.

Testene bruger den rigtige ``SbsysClient`` med en httpx-MockTransport, så klientens
fejlmapning (404 → SbsysNotFoundError osv.) er med. Svarene har samme form, som
testmiljøet gav (PrimaryPart med ``PartId``, sikkerhedsgrupper med indlejrede brugere).
"""

import httpx
import pytest
from sbsys import SbsysClient, SbsysSettings

from app.core.config import settings
from app.integrations.case_system import CaseNotFound, CaseSystemError, get_case_system
from app.integrations.group_directory import GroupDirectoryError
from app.integrations.sbsys import SbsysCaseSystemClient, SbsysGroupDirectory

SAG = {
    "Id": 296,
    "Nummer": "27.00.00-G01-1-26",
    "SagsTitel": "Sprog+",
    "PrimaryPart": {"PartId": 62, "PartType": "Person", "Navn": "Test"},
    "Behandler": {"Id": 7, "LogonId": "AZ12345", "Navn": "Leder"},
    "Ansaettelsessted": {
        "Id": 3,
        "Uuid": "00000000-0000-0000-0000-000000000003",
        "Navn": "Skole A",
    },
    "ErBeskyttet": True,
    "SecuritySetId": 5,
}
SAET = {
    "Id": 5,
    "Brugere": [{"Id": 8, "LogonId": "DOMAENE\\az22222"}, {"Id": 9, "LogonId": "robot-x"}],
    "Sikkerhedsgrupper": [{"Id": 11, "Navn": "AF 1", "Brugere": [{"Id": 1, "LogonId": "az1"}]}],
}


def _client(routes: dict[tuple[str, str], tuple[int, object]]) -> SbsysClient:
    def handler(request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        status, body = routes.get(key, (404, {"Message": "not found"}))
        return httpx.Response(status, json=body)

    http = httpx.Client(base_url="https://sbsys.test", transport=httpx.MockTransport(handler))
    return SbsysClient(
        SbsysSettings(base_url="https://sbsys.test", token="t", max_retries=0, _env_file=None),
        http_client=http,
    )


@pytest.fixture()
def sbsys():
    return _client(
        {
            ("GET", "/api/sag/296"): (200, SAG),
            ("GET", "/api/sag/296/securityset"): (200, SAET),
            ("POST", "/api/sag/search"): (
                200,
                {"Results": [SAG, {**SAG, "Id": 297, "Nummer": "27.00.00-G01-1-26X"}]},
            ),
            ("GET", "/api/bruger/information"): (
                200,
                {"Id": 1, "LogonId": "az1", "ErAktiv": True, "SikkerhedsgruppeIds": [11, 12]},
            ),
        }
    )


def test_case_data(sbsys):
    data = SbsysCaseSystemClient(sbsys).get_case("296")
    assert (data.case_id, data.case_number, data.enhed, data.title) == (
        "296",
        "27.00.00-G01-1-26",
        "Skole A",
        "Sprog+",
    )


def test_principals_caseworker_persons_and_groups(sbsys):
    principals = SbsysCaseSystemClient(sbsys).get_principals("296")
    # Behandler og personer normaliseres (store bogstaver, domæne-præfiks).
    assert principals.users == {"az12345", "az22222", "robot-x"}
    assert principals.groups == {"11"}


def test_find_case_id_by_exact_number(sbsys):
    assert SbsysCaseSystemClient(sbsys).find_case_id("27.00.00-G01-1-26") == "296"
    with pytest.raises(CaseNotFound):
        SbsysCaseSystemClient(sbsys).find_case_id("27.00.00-G01-1-99")


@pytest.mark.parametrize("case_id", ["999", "abc", "0", "-1"])
def test_unknown_case_is_not_found(sbsys, case_id):
    with pytest.raises(CaseNotFound):
        SbsysCaseSystemClient(sbsys).get_case(case_id)
    with pytest.raises(CaseNotFound):
        SbsysCaseSystemClient(sbsys).get_principals(case_id)


def test_server_error_is_case_system_error():
    client = _client({("GET", "/api/sag/296"): (500, {"Message": "boom"})})
    with pytest.raises(CaseSystemError):
        SbsysCaseSystemClient(client).get_principals("296")


def test_user_groups(sbsys):
    assert SbsysGroupDirectory(sbsys).get_groups("az1") == ["11", "12"]


def test_unknown_or_inactive_user_has_no_groups():
    unknown = _client({})
    assert SbsysGroupDirectory(unknown).get_groups("az1") == []
    inactive = _client(
        {
            ("GET", "/api/bruger/information"): (
                200,
                {"LogonId": "az1", "ErAktiv": False, "SikkerhedsgruppeIds": [11]},
            )
        }
    )
    assert SbsysGroupDirectory(inactive).get_groups("az1") == []


def test_other_user_in_answer_gives_no_groups():
    other = _client(
        {
            ("GET", "/api/bruger/information"): (
                200,
                {"LogonId": "az2", "ErAktiv": True, "SikkerhedsgruppeIds": [11]},
            )
        }
    )
    assert SbsysGroupDirectory(other).get_groups("az1") == []


def test_group_lookup_error():
    down = _client({("GET", "/api/bruger/information"): (503, {"Message": "down"})})
    with pytest.raises(GroupDirectoryError):
        SbsysGroupDirectory(down).get_groups("az1")


def test_unconfigured_sbsys_client_is_case_system_error(session, monkeypatch):
    from app.integrations import sbsys as sbsys_module

    monkeypatch.setattr(settings, "SBSYS_CLIENT", "sbsys")
    sbsys_module.get_sbsys_client.cache_clear()
    monkeypatch.setattr(
        sbsys_module.SbsysClient,
        "from_env",
        classmethod(lambda cls: (_ for _ in ()).throw(ValueError("x"))),
    )
    with pytest.raises(CaseSystemError):
        get_case_system("sbsys", session)
    sbsys_module.get_sbsys_client.cache_clear()


def test_login_uses_sbsys_groups(client, user, world, monkeypatch, sbsys):
    """Hele vejen: GROUP_DIRECTORY_CLIENT=sbsys giver adgang via gruppen på sagen."""
    from app.integrations import sbsys as sbsys_module

    monkeypatch.setattr(settings, "GROUP_DIRECTORY_CLIENT", "sbsys")
    monkeypatch.setattr(sbsys_module, "get_sbsys_client", lambda: sbsys)
    run = world.run("e1", case="S-1")
    world.case_group("11", "S-1")
    login = client.post("/api/v2/me/login", headers=user("az1")).json()
    assert login["groups"] == ["11", "12"]
    response = client.get("/api/v2/runs/overview", headers=user("az1"))
    assert {i["id"] for i in response.json()["items"]} == {run}
