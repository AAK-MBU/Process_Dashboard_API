"""API v2 package: kørsler begrænset til det, den kaldende bruger har adgang til."""

from app.api.v2.api import api_router

__all__ = ["api_router"]
