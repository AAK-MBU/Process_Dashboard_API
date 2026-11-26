"""Godkendelse af v2-brugerkald (kontraktens afsnit 1)."""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlmodel import select

from app.core.config import settings
from app.models import AuditLog
from tests.conftest import assertion

OVERVIEW = "/api/v2/runs/overview"


def _other_private_key() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def test_valid_assertion(client, keys):
    response = client.get(
        OVERVIEW, headers={"X-API-Key": keys["bff"], "X-User-Assertion": assertion("az1")}
    )
    assert response.status_code == 200, response.text


def test_missing_api_key(client):
    response = client.get(OVERVIEW, headers={"X-User-Assertion": assertion("az1")})
    assert response.status_code in (401, 403)


@pytest.mark.parametrize("role", ["user", "admin"])
def test_non_bff_role_is_403(client, keys, role):
    response = client.get(
        OVERVIEW, headers={"X-API-Key": keys[role], "X-User-Assertion": assertion("az1")}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "not-a-jwt",
        assertion("az1", iss="someone-else"),
        assertion("az1", aud="pov-api-v1"),
        assertion("az1", lifetime=61),  # exp - iat > 60
        assertion("az1", iat_offset=-120),  # udløbet
        assertion("az1", key=_other_private_key()),  # forkert nøgle
        assertion("az1", key="hs-secret", algorithm="HS256"),  # forkert algoritme
        assertion("az 1"),  # ugyldigt az-ident
    ],
)
def test_invalid_assertion_is_401(client, keys, token):
    hdrs = {"X-API-Key": keys["bff"]}
    if token is not None:
        hdrs["X-User-Assertion"] = token
    assert client.get(OVERVIEW, headers=hdrs).status_code == 401


def test_lifetime_of_exactly_60_seconds_is_accepted(client, keys):
    hdrs = {"X-API-Key": keys["bff"], "X-User-Assertion": assertion("az1", lifetime=60)}
    assert client.get(OVERVIEW, headers=hdrs).status_code == 200


def test_plain_az_ident_only_when_enabled(client, keys, monkeypatch):
    hdrs = {"X-API-Key": keys["bff"], "X-AZ-Ident": "AZ1"}
    assert client.get(OVERVIEW, headers=hdrs).status_code == 401
    monkeypatch.setattr(settings, "V2_ALLOW_PLAIN_AZ_IDENT", True)
    response = client.get("/api/v2/me/access", headers=hdrs)
    assert response.status_code == 200
    assert response.json()["az_ident"] == "az1"


def test_public_key_from_file(client, keys, monkeypatch, tmp_path):
    pem = settings.BFF_ASSERTION_PUBLIC_KEY
    path = tmp_path / "bff.pem"
    path.write_text(pem)
    monkeypatch.setattr(settings, "BFF_ASSERTION_PUBLIC_KEY", None)
    monkeypatch.setattr(settings, "BFF_ASSERTION_PUBLIC_KEY_FILE", str(path))
    hdrs = {"X-API-Key": keys["bff"], "X-User-Assertion": assertion("az1")}
    assert client.get(OVERVIEW, headers=hdrs).status_code == 200


def test_no_public_key_configured_is_401(client, keys, monkeypatch):
    monkeypatch.setattr(settings, "BFF_ASSERTION_PUBLIC_KEY", None)
    monkeypatch.setattr(settings, "BFF_ASSERTION_PUBLIC_KEY_FILE", None)
    hdrs = {"X-API-Key": keys["bff"], "X-User-Assertion": assertion("az1")}
    assert client.get(OVERVIEW, headers=hdrs).status_code == 401


def test_sub_is_lowercased_and_audited(client, keys, session):
    hdrs = {
        "X-API-Key": keys["bff"],
        "X-User-Assertion": assertion("AZ77"),
        "x-action": "list-runs",
        "x-user": "someone@else",
    }
    response = client.get("/api/v2/me/access", headers=hdrs)
    assert response.json()["az_ident"] == "az77"
    log = session.exec(select(AuditLog).where(AuditLog.path == "/api/v2/me/access")).all()[-1]
    assert log.user_email == "az77"
    assert log.action == "list-runs"


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/v2/runs/"),
        ("get", "/api/v2/runs/1"),
        ("get", "/api/v2/runs/facets?field=process_id"),
        ("post", "/api/v2/runs/counts"),
        ("get", "/api/v2/me/access"),
        ("get", "/api/v2/cases"),
        ("put", "/api/v2/cases/sbsys/1"),
        ("post", "/api/v2/cases/sbsys/1/runs"),
        ("post", "/api/v2/actions/execute"),
        ("post", "/api/v2/step-runs/1/rerun"),
    ],
)
def test_every_user_endpoint_requires_bff_and_assertion(client, keys, method, path):
    body = {"ref": "x", "formData": {}} if "execute" in path else {"workflow": "x"}
    as_user = {"X-API-Key": keys["user"], "X-User-Assertion": assertion("az1")}
    no_assertion = {"X-API-Key": keys["bff"]}
    assert client.request(method.upper(), path, headers=as_user, json=body).status_code == 403
    assert client.request(method.upper(), path, headers=no_assertion, json=body).status_code == 401
