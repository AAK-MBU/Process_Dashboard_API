"""Kører Sprog+-flowet gennem API v2 mod en kørende API (fx med SPIFF_URL mod Spiff dev).

Forudsætninger:

- Sprog+-modellen er uploadet til Spiff (``spiff-testflow/scripts/upload.py``).
- API'et er sat op med ``scripts/setup_sprog_plus.py`` og har en nøgle med rollen ``bff``.
- Brugerne kan se sagen: AF og PUF skal have sagsadgang (fx ``--mock-case ... --access``
  med ``SBSYS_CLIENT=testdata``, eller rigtig adgang i SBSYS). SL får adgang som deltager.

Identitet: ``X-API-Key`` (bff-nøglen) og enten ``X-AZ-Ident`` (kræver
``V2_ALLOW_PLAIN_AZ_IDENT=1`` på API'et) eller en ES256-assertion med ``--assertion-key``
(kræver ``python-jose`` som i API'ets miljø: kør med ``uv run``).

    uv run python scripts/sprogplus_api_test.py --case-id 770001 \\
        --af az11111 --sl az22222 --puf az33333 --other az44444
    uv run python scripts/sprogplus_api_test.py godkendt          # kun ét forløb

Indstillinger kan også gives som miljøvariabler: API_URL, BFF_API_KEY (eller
BFF_API_KEY_FILE), SPROG_CASE_ID, SPROG_AF, SPROG_SL, SPROG_PUF, SPROG_OTHER,
BFF_ASSERTION_PRIVATE_KEY_FILE.

Forløb pr. scenarie (``godkendt``, ``afvist-sl``, ``afvist-puf``):

1. AF åbner sagen og henter startformularen.
2. Start med ugyldige data → forventet 422 med ``extraErrors``.
3. Start med gyldige data (skolelederen = ``--sl``).
4. ``--other`` ser SL-steppet uden handling ("tildelt en anden").
5. SL åbner og indsender sin opgave via ``/actions/execute``; PUF det samme.
6. Step-status og kørslens status vises og sammenlignes med det forventede.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

SCENARIER = ("godkendt", "afvist-sl", "afvist-puf")
FORVENTET = {
    "godkendt": ["completed", "completed"],
    "afvist-sl": ["completed", "skipped"],
    "afvist-puf": ["completed", "completed"],
}


class Api:
    def __init__(self, url: str, key: str, assertion_key: str | None):
        self.url = url.rstrip("/")
        self.key = key
        self.assertion_key = assertion_key

    def _identity(self, az: str) -> dict[str, str]:
        if not self.assertion_key:
            return {"X-AZ-Ident": az}
        from jose import jwt  # python-jose, som i API'ets miljø

        now = int(time.time())
        claims = {
            "iss": "pov-bff",
            "aud": "pov-api-v2",
            "sub": az.lower(),
            "iat": now,
            "exp": now + 30,
            "jti": uuid.uuid4().hex,
        }
        with open(self.assertion_key, encoding="utf-8") as f:
            return {"X-User-Assertion": jwt.encode(claims, f.read(), algorithm="ES256")}

    def call(self, method: str, path: str, az: str, body: Any = None) -> tuple[int, Any]:
        headers = {"X-API-Key": self.key, "Accept": "application/json", **self._identity(az)}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        except urllib.error.URLError as e:
            return 0, str(e.reason)
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, raw.decode("utf-8", "replace")


def kort(value: Any, n: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[:n]


def handling(step: dict) -> str | None:
    element = step.get("action_element") or {}
    actions = element.get("actions") or []
    return actions[0]["ref"] if actions else None


def udfoer(api: Api, az: str, run_id: int, index: int, form: dict, navn: str) -> bool:
    status, run = api.call("GET", f"/api/v2/runs/{run_id}", az)
    if status != 200:
        print(f"  {navn}: kan ikke se kørslen (HTTP {status} {kort(run, 200)})")
        return False
    step = run["steps"][index]
    ref = handling(step)
    if not ref:
        print(
            f"  {navn}: ingen handling på '{step.get('name')}' ({step.get('status')}): "
            f"{kort(step.get('action_element'), 200)}"
        )
        return False
    status, svar = api.call("POST", "/api/v2/actions/execute", az, {"ref": ref})
    if status != 200 or svar.get("type") != "view":
        print(f"  {navn}: åbn gav HTTP {status} {kort(svar)}")
        return False
    view = svar["view"]
    print(
        f"  {navn}: formular '{view.get('title')}', felter {sorted((view.get('schema') or {}).get('properties', {}))}"
    )
    status, svar = api.call(
        "POST", "/api/v2/actions/execute", az, {"ref": view["actions"][0]["ref"], "formData": form}
    )
    ok = status == 200 and svar.get("type") == "close"
    print(
        f"  {navn}: send gav HTTP {status} {svar.get('type') if isinstance(svar, dict) else ''} "
        f"{(svar or {}).get('message') if isinstance(svar, dict) else kort(svar)}"
    )
    if not ok and isinstance(svar, dict) and svar.get("type") == "view":
        print(f"    extraErrors: {kort(svar['view'].get('extraErrors'))}")
    return ok


def scenarie(api: Api, navn: str, args) -> bool:
    print(f"\n=== {navn}")
    sag = f"/api/v2/cases/sbsys/{args.case_id}"
    status, side = api.call("PUT", sag, args.af)
    print(f"  AF åbner sagen: HTTP {status}{'' if status == 200 else ' ' + kort(side)}")
    if status != 200:
        return False
    status, form = api.call("GET", f"{sag}/workflows/sprog-plus/start-form", args.af)
    felter = (
        sorted(((form or {}).get("schema") or {}).get("properties", {})) if status == 200 else None
    )
    print(f"  Startformular: HTTP {status}, felter {felter if felter is not None else kort(form)}")
    if status != 200 or not felter:
        return False

    status, svar = api.call(
        "POST",
        f"{sag}/runs",
        args.af,
        {"workflow": "sprog-plus", "formData": {"skoleleder": "ikke-et-az"}},
    )
    ok_422 = status == 422
    print(
        f"  Ugyldig start: HTTP {status} {'OK' if ok_422 else '(forventet 422)'} "
        f"{sorted((svar or {}).get('extraErrors', {})) if isinstance(svar, dict) else ''}"
    )

    data = {
        "dokument": "Testdokument.pdf",
        "skoleleder": args.sl,
        "kommentar": f"sprogplus_api_test {navn}",
    }
    status, run = api.call(
        "POST", f"{sag}/runs", args.af, {"workflow": "sprog-plus", "formData": data}
    )
    if status != 201:
        print(f"  Start: HTTP {status} {kort(run)}")
        return False
    run_id = run["id"]
    print(f"  Start: HTTP 201, kørsel {run_id}, steps {[s['status'] for s in run['steps']]}")

    tildelt_ok = True
    if args.other:
        status, set_af_anden = api.call("GET", f"/api/v2/runs/{run_id}", args.other)
        if status == 200:
            tildelt_ok = handling(set_af_anden["steps"][0]) is None
            beskrivelse = (set_af_anden["steps"][0].get("action_element") or {}).get("description")
            print(
                f"  Anden bruger på SL-steppet: {'ingen handling' if tildelt_ok else 'HAR EN HANDLING'} ({beskrivelse})"
            )
        else:
            print(f"  Anden bruger kan ikke se kørslen (HTTP {status})")

    sl = "afvist" if navn == "afvist-sl" else "godkendt"
    ok = udfoer(
        api, args.sl, run_id, 0, {"beslutning_skoleleder": sl, "kommentar_skoleleder": "test"}, "SL"
    )
    if ok and navn != "afvist-sl":
        form = (
            {"beslutning_puf": "afvist", "kommentar_puf": "test"}
            if navn == "afvist-puf"
            else {
                "beslutning_puf": "godkendt",
                "f2_sagsnummer": "F2-TEST-1",
                "kommentar_puf": "test",
            }
        )
        ok = udfoer(api, args.puf, run_id, 1, form, "PUF")

    status, slut = api.call("GET", f"/api/v2/runs/{run_id}", args.af)
    steps = [s["status"] for s in slut["steps"]] if status == 200 else None
    rigtig = steps == FORVENTET[navn] and slut.get("status") == "completed"
    print(
        f"  Slut: kørsel {slut.get('status') if status == 200 else status}, steps {steps} "
        f"{'OK' if rigtig else '(forventet ' + str(FORVENTET[navn]) + ', completed)'}"
    )
    return ok and ok_422 and tildelt_ok and rigtig


def _key(args) -> str:
    if args.key:
        return args.key
    path = os.environ.get("BFF_API_KEY_FILE")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    sys.exit("Mangler bff-nøglen: --key, BFF_API_KEY eller BFF_API_KEY_FILE")


def main() -> int:
    env = os.environ.get
    parser = argparse.ArgumentParser(description="Kør Sprog+ gennem API v2.")
    parser.add_argument("scenarier", nargs="*", help=f"{', '.join(SCENARIER)} (standard: alle)")
    parser.add_argument("--api-url", default=env("API_URL", "http://localhost:8000"))
    parser.add_argument("--key", default=env("BFF_API_KEY"), help="API-nøgle med rollen bff")
    parser.add_argument(
        "--assertion-key",
        default=env("BFF_ASSERTION_PRIVATE_KEY_FILE"),
        help="ES256-nøgle (PEM); uden den sendes X-AZ-Ident",
    )
    parser.add_argument(
        "--case-id", default=env("SPROG_CASE_ID"), required=not env("SPROG_CASE_ID")
    )
    parser.add_argument("--af", default=env("SPROG_AF"), required=not env("SPROG_AF"))
    parser.add_argument("--sl", default=env("SPROG_SL"), required=not env("SPROG_SL"))
    parser.add_argument("--puf", default=env("SPROG_PUF"), required=not env("SPROG_PUF"))
    parser.add_argument(
        "--other", default=env("SPROG_OTHER"), help="Bruger, der ikke er valgt som SL"
    )
    args = parser.parse_args()
    ukendte = [s for s in args.scenarier if s not in SCENARIER]
    if ukendte:
        parser.error(f"ukendt scenarie: {', '.join(ukendte)}")

    api = Api(args.api_url, _key(args), args.assertion_key)
    resultater = {s: scenarie(api, s, args) for s in (args.scenarier or SCENARIER)}
    print("\nResultat:", ", ".join(f"{s} {'OK' if r else 'FEJL'}" for s, r in resultater.items()))
    return 0 if all(resultater.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
