"""Hvad den kaldende bruger har adgang til."""

from fastapi import APIRouter

from app.api.dependencies import RunAccessServiceDep
from app.api.v2.identity import V2User
from app.models.v2 import UserAccessSummary

router = APIRouter()


@router.get(
    "/access",
    response_model=UserAccessSummary,
    summary="Adgang for den kaldende bruger",
    description=(
        "Sager i case_access, kørsler brugeren er aktiv deltager på, og antal kørsler "
        "brugeren kan se."
    ),
)
def get_my_access(az_ident: V2User, access: RunAccessServiceDep) -> UserAccessSummary:
    return access.summary(az_ident)
