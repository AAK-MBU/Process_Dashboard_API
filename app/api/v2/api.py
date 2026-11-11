"""API v2 router aggregator."""

from fastapi import APIRouter

from app.api.v2.endpoints import me, mock, runs

api_router = APIRouter()

api_router.include_router(runs.router, prefix="/runs", tags=["v2-runs"])
api_router.include_router(me.router, prefix="/me", tags=["v2-me"])
api_router.include_router(mock.router, prefix="/mock", tags=["v2-mock"])
