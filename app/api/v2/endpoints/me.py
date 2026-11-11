"""Hvad den kaldende bruger har adgang til."""

from fastapi import APIRouter

from app.api.dependencies import AzIdentDep, RunAccessServiceDep
from app.models import UserAccessSummary

router = APIRouter()


@router.get(
    "/access",
    response_model=UserAccessSummary,
    summary="Adgang for den kaldende bruger",
    description=(
        "Sager i SBSYS-adgangstabellen, kørsler brugeren er aktiv deltager på, og antal "
        "kørsler brugeren kan se. Brugeren angives med X-AZ-Ident."
    ),
)
def get_my_access(az_ident: AzIdentDep, access: RunAccessServiceDep) -> UserAccessSummary:
    """Opsummér az-identets adgang."""
    return access.summary(az_ident)
