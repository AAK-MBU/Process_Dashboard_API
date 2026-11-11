"""Mock af SBSYS' adgangstabel, så adgangsfilteret kan afprøves uden SBSYS.

Alle endpoints kræver en admin-nøgle. Tabellen erstattes af den rigtige
SBSYS-adgangstabel, når den er tilgængelig.
"""

from fastapi import APIRouter, HTTPException, Query, status

from app.api.dependencies import RequireAdminKey, RunAccessServiceDep
from app.models import SbsysAccessCreate, SbsysAccessPublic

router = APIRouter()


@router.get(
    "/sbsys-access",
    response_model=list[SbsysAccessPublic],
    summary="[Mock] List SBSYS-adgang",
)
def list_sbsys_access(
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
    az_ident: str | None = Query(None, description="Kun rækker for dette az-ident"),
) -> list[SbsysAccessPublic]:
    """List rækker i mock-tabellen."""
    try:
        rows = access.list_mock_access(az_ident)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return [SbsysAccessPublic.model_validate(row, from_attributes=True) for row in rows]


@router.post(
    "/sbsys-access",
    response_model=SbsysAccessPublic,
    status_code=status.HTTP_201_CREATED,
    summary="[Mock] Giv et az-ident adgang til en sag",
)
def add_sbsys_access(
    body: SbsysAccessCreate, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> SbsysAccessPublic:
    """Tilføj en række. Findes den allerede, returneres den uændret."""
    try:
        row = access.add_mock_access(body.az_ident, body.sbsys_case_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return SbsysAccessPublic.model_validate(row, from_attributes=True)


@router.delete(
    "/sbsys-access",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="[Mock] Fjern et az-idents adgang til en sag",
)
def remove_sbsys_access(
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
    az_ident: str = Query(...),
    sbsys_case_id: str = Query(...),
) -> None:
    """Slet en række."""
    try:
        access.remove_mock_access(az_ident, sbsys_case_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
