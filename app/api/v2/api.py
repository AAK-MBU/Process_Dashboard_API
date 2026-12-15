"""API v2 router aggregator."""

from fastapi import APIRouter

from app.api.v2.endpoints import actions, admin, cases, me, runs, step_runs

api_router = APIRouter()

api_router.include_router(runs.router, prefix="/runs", tags=["v2-runs"])
api_router.include_router(step_runs.router, prefix="/step-runs", tags=["v2-runs"])
api_router.include_router(cases.router, prefix="/cases", tags=["v2-cases"])
api_router.include_router(actions.router, prefix="/actions", tags=["v2-actions"])
api_router.include_router(me.router, prefix="/me", tags=["v2-me"])
api_router.include_router(admin.router, prefix="/admin", tags=["v2-admin"])
