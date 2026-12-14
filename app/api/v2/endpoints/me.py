"""Den kaldende bruger: login og adgang."""

from fastapi import APIRouter

from app.api.dependencies import RunAccessServiceDep
from app.api.v2.identity import V2User
from app.models.v2 import LoginResult, UserAccessSummary

router = APIRouter()


@router.post(
    "/login",
    response_model=LoginResult,
    summary="Login: slå brugerens sikkerhedsgrupper op",
    description=(
        "BFF'en kalder ved login. Brugerens sikkerhedsgrupper slås op igen og gælder, til "
        "brugeren logger ind igen (og højst til næste nat). Fejler opslaget, svares "
        "group_lookup_failed=true, og brugeren har kun adgang givet direkte til az-identet."
    ),
)
def login(az_ident: V2User, access: RunAccessServiceDep) -> LoginResult:
    principals, failed = access.groups.login(az_ident)
    return LoginResult(
        az_ident=az_ident, groups=list(principals.groups), group_lookup_failed=failed
    )


@router.get(
    "/access",
    response_model=UserAccessSummary,
    summary="Adgang for den kaldende bruger",
    description=(
        "Brugerens sikkerhedsgrupper, sager hvor brugerens az-ident eller en af grupperne "
        "står i case_principal, kørsler brugeren er aktiv deltager på, og antal kørsler "
        "brugeren kan se."
    ),
)
def get_my_access(az_ident: V2User, access: RunAccessServiceDep) -> UserAccessSummary:
    return access.summary(az_ident)
