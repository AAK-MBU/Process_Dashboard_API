"""Main application file for FastAPI app"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi_pagination import add_pagination

from app.api.dependencies import verify_api_key
from app.api.v1 import api_router
from app.api.v2 import api_router as api_router_v2
from app.core import settings
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ResourceNotFoundError,
    StepRunError,
)
from app.db.database import create_db_and_tables
from app.integrations.spiff_events import SpiffEventListener, SpiffEventStore
from app.middleware.audit_middleware_asgi import AuditLogMiddleware
from app.models.events import register_events
from app.services import background, spiff_sync


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Opretter tabeller og events, starter Spiff-lytteren, når den er slået til, og
    baggrundsjobbene (afstemning mod Spiff, afsendelse af notifikationer og fristjob).

    Lytterens buffer ligger på ``app.state.spiff_events`` (``None``, når
    ``SPIFF_EVENTS_ENABLED`` er falsk). Lytteren gemmer og behandler hver hændelse med
    ``spiff_sync.store_and_apply`` før kvittering.
    """
    create_db_and_tables()
    register_events()

    app.state.spiff_events = None
    listener = None
    if settings.SPIFF_EVENTS_ENABLED:
        store = SpiffEventStore(
            maxlen=settings.SPIFF_EVENTS_BUFFER_SIZE,
            capture_file=(
                Path(settings.SPIFF_EVENTS_CAPTURE_FILE)
                if settings.SPIFF_EVENTS_CAPTURE_FILE
                else None
            ),
        )
        listener = SpiffEventListener(
            settings.SPIFF_EVENTS_HOST,
            settings.SPIFF_EVENTS_PORT,
            store,
            allowed_hosts=settings.SPIFF_EVENTS_ALLOWED_HOSTS,
            handler=spiff_sync.store_and_apply,
        )
        await listener.start()
        app.state.spiff_events = store
    jobs = background.start_jobs()
    try:
        yield
    finally:
        await background.stop_jobs(jobs)
        if listener is not None:
            await listener.stop()


app = FastAPI(
    title=settings.APP_NAME,
    description=settings.APP_DESCRIPTION,
    version=settings.APP_VERSION,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    swagger_ui_parameters={
        "persistAuthorization": True,
    },
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(AuditLogMiddleware)

# Configure pagination (must be before including routers)
add_pagination(app)

app.include_router(
    api_router,
    prefix=settings.API_V1_PREFIX,
    dependencies=[Depends(verify_api_key)],
)
app.include_router(
    api_router_v2,
    prefix=settings.API_V2_PREFIX,
    dependencies=[Depends(verify_api_key)],
)


# Exception handlers
@app.exception_handler(ResourceNotFoundError)
async def resource_not_found_handler(request: Request, exc: ResourceNotFoundError) -> JSONResponse:
    """Handle resource not found errors."""
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={
            "detail": exc.message,
            "resource_type": exc.resource_type,
            "resource_id": str(exc.resource_id),
        },
    )


@app.exception_handler(AuthenticationError)
async def authentication_error_handler(request: Request, exc: AuthenticationError) -> JSONResponse:
    """Handle authentication errors."""
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": str(exc)},
        headers={"WWW-Authenticate": "ApiKey"},
    )


@app.exception_handler(AuthorizationError)
async def authorization_error_handler(request: Request, exc: AuthorizationError) -> JSONResponse:
    """Handle authorization errors."""
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": str(exc)},
    )


@app.exception_handler(StepRunError)
async def step_run_error_handler(request: Request, exc: StepRunError) -> JSONResponse:
    """Handle step run errors."""
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": str(exc)},
    )


# Health check endpoints
@app.get("/", tags=["health"], include_in_schema=False)
async def root():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "app_name": settings.APP_NAME,
        "app_version": settings.APP_VERSION,
    }


@app.get("/health", tags=["health"])
async def health_check():
    """Health check endpoint"""
    return {"status": "ok"}
