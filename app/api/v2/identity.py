"""Hvem et v2-brugerkald foretages på vegne af (kontraktens afsnit 1).

BFF'en kalder med sin API-nøgle (rolle ``bff``) og en kortlivet ES256-JWT i
``X-User-Assertion``. JWT'ens ``sub`` er brugerens az-ident med små bogstaver.
Nøglen verificeres med BFF'ens offentlige nøgle fra ``BFF_ASSERTION_PUBLIC_KEY`` eller
filen i ``BFF_ASSERTION_PUBLIC_KEY_FILE``.

``V2_ALLOW_PLAIN_AZ_IDENT=1`` tillader i stedet headeren ``X-AZ-Ident`` (kun til test).
Det verificerede az-ident lægges i ``request.state.audit_user``, som audit-loggen bruger.
"""

import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from jose import JWTError, jwt

from app.api.dependencies import verify_api_key
from app.core.config import settings
from app.models import ApiKey, normalize_az_ident

logger = logging.getLogger(__name__)

ASSERTION_ISSUER = "pov-bff"
ASSERTION_AUDIENCE = "pov-api-v2"
ASSERTION_MAX_LIFETIME_SECONDS = 60
BFF_ROLE = "bff"


@lru_cache(maxsize=4)
def _read_key_file(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def bff_public_key() -> str | None:
    """BFF'ens offentlige nøgle (PEM), eller None hvis den ikke er sat op."""
    if settings.BFF_ASSERTION_PUBLIC_KEY:
        return settings.BFF_ASSERTION_PUBLIC_KEY.replace("\\n", "\n")
    if settings.BFF_ASSERTION_PUBLIC_KEY_FILE:
        try:
            return _read_key_file(settings.BFF_ASSERTION_PUBLIC_KEY_FILE)
        except OSError:
            logger.error("Cannot read BFF_ASSERTION_PUBLIC_KEY_FILE")
    return None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def verify_user_assertion(token: str) -> str:
    """Verificér JWT'en og returnér az-identet fra ``sub``.

    Raises:
        HTTPException: 401 ved manglende nøgleopsætning, ugyldig signatur, forkert
            iss/aud, udløbet token, manglende claims eller exp - iat > 60
    """
    key = bff_public_key()
    if not key:
        logger.error("X-User-Assertion received but no BFF public key is configured")
        raise _unauthorized("User assertion cannot be verified")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["ES256"],
            audience=ASSERTION_AUDIENCE,
            issuer=ASSERTION_ISSUER,
            options={"require_exp": True, "require_iat": True, "require_sub": True},
        )
    except JWTError as e:
        raise _unauthorized("Invalid user assertion") from e
    iat, exp = claims.get("iat"), claims.get("exp")
    if not isinstance(iat, int | float) or not isinstance(exp, int | float):
        raise _unauthorized("Invalid user assertion")
    if exp - iat > ASSERTION_MAX_LIFETIME_SECONDS:
        raise _unauthorized("User assertion lifetime exceeds 60 seconds")
    try:
        return normalize_az_ident(str(claims["sub"]))
    except ValueError as e:
        raise _unauthorized("Invalid subject in user assertion") from e


def require_v2_user(
    request: Request,
    api_key: ApiKey = Depends(verify_api_key),
    x_user_assertion: str | None = Header(
        default=None,
        alias="X-User-Assertion",
        description="ES256-JWT fra BFF'en med brugerens az-ident i sub",
    ),
    x_az_ident: str | None = Header(
        default=None,
        alias="X-AZ-Ident",
        description="Kun når V2_ALLOW_PLAIN_AZ_IDENT=1 (test)",
    ),
) -> str:
    """Kræv en BFF-nøgle og en gyldig brugerassertion. Returnerer az-identet (små bogstaver).

    Raises:
        HTTPException: 403, hvis nøglen ikke har rollen ``bff``; 401 ved en manglende
            eller ugyldig assertion
    """
    if api_key.role != BFF_ROLE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API v2 user calls require an API key with role 'bff'",
        )
    if x_user_assertion:
        az_ident = verify_user_assertion(x_user_assertion.strip())
    elif settings.V2_ALLOW_PLAIN_AZ_IDENT and x_az_ident and x_az_ident.strip():
        try:
            az_ident = normalize_az_ident(x_az_ident)
        except ValueError as e:
            raise _unauthorized(str(e)) from e
    else:
        raise _unauthorized("X-User-Assertion header is required")
    request.state.audit_user = az_ident
    return az_ident


V2User = Annotated[str, Depends(require_v2_user)]
