from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routers import auth, cases, documents, extraction, health, users
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware, UploadSizeLimitMiddleware

DESCRIPTION = """
TraceIPO: decision support for IPO appraisal.

**AI finds and drafts. Code calculates. People decide.** The API never makes or executes an
investment decision. Authorize with `POST /api/v1/auth/login` (the lock icon below).

Roles: `analyst` builds cases, `reviewer` checks and decides, `admin` manages users.
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = FastAPI(
        title=f"{settings.app_name} API",
        version=settings.app_version,
        description=DESCRIPTION,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )
    app.add_middleware(UploadSizeLimitMiddleware, max_bytes=settings.max_upload_bytes)
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    api_v1 = APIRouter(prefix="/api/v1")
    for module in (auth, users, cases, documents, extraction):
        api_v1.include_router(module.router)
    app.include_router(health.router)
    app.include_router(api_v1)

    get_logger(__name__).info(
        "app_started",
        environment=settings.environment,
        storage=settings.storage_backend,
        demo_accounts=settings.demo_accounts_active,
    )
    return app


app = create_app()
