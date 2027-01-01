import asyncio  # noqa: F401
import logging
import time
import uuid
from contextlib import asynccontextmanager
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.openapi.utils import get_openapi
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select
from backend.app.errors.error import AppError, build_error_response
from backend.app.database import AsyncSessionLocal, init_db  # noqa: F401
from backend.app.config import settings
from backend.app.demo import demo_read_only_middleware
from backend.app.demo_sanitize import sanitize_demo_database
from backend.app.logging_config import configure_logging
from backend.app.models.auth import User
from backend.app.models.library_storage import StorageMigration
from backend.app.storage.filesystem import StorageUnavailable
from backend.app.services.storage_gate import StorageMiddleware, storage_gate
from backend.app.services.library_storage import (
    initialize_library,
    acquire_storage_lease,
    release_storage_lease,
    reload_storage_config,
    sync_storage_state_from_event,
)
from backend.app.routers import (
    admin,
    albums,
    auth,
    batches,
    config,
    events,
    lookalikes,
    media,
    notifications,
    storage,
    tags,
    users,
)
from backend.app.routers.deps import docs_user
from backend.app.services.database_repair import repair_database_after_migrations
from backend.app.services.events import (
    EVENT_RELOAD_APP_CONFIG,
    EVENT_STORAGE_UPDATED,
    event_hub,
)
from backend.app.services.media.processing import MediaProcessingService  # noqa: F401
from backend.app.services.media.upload import MediaUploadService  # noqa: F401
from backend.app.services.tagger_settings import (
    apply_saved_runtime_config,
    load_saved_tagger_backend,  # noqa: F401
)
from backend.app.ml.tagger import tagger  # noqa: F401
from backend.app.ml.embedding import embedding_backend  # noqa: F401
from backend.app.ml.ocr import ocr_backend  # noqa: F401
from backend.app.services.library_classification import MediaLibraryEnrichmentService  # noqa: F401
from backend.app.utils.rate_limit import rate_limit_store
from backend.app.workers.media_workers import (
    WorkerRuntime,
    _MlStartupState,  # noqa: F401
    _initialize_ml_services,  # noqa: F401
    _mark_tagging_job_failed,  # noqa: F401
    _recover_pending_embedding_backfill_jobs,  # noqa: F401
    _recover_pending_media_jobs,  # noqa: F401
    _retry_failed_media_jobs,  # noqa: F401
    _run_library_enrichment_after_post_tag,  # noqa: F401
    ml_startup_state,
    start_worker_runtime,
    stop_worker_runtime,
)

configure_logging(settings.log_level)
logger = logging.getLogger("backend.app")
API_VERSION = settings.app_version
OPENAPI_TAGS = [
    {"name": name}
    for name in (
        "auth",
        "users",
        "media",
        "albums",
        "tags",
        "admin",
        "batches",
        "notifications",
        "config",
        "events",
    )
]
OPENAPI_SERVERS = [
    {"url": "/", "description": "Current origin"},
    {"url": "http://localhost:8000", "description": "Local development server"},
    {"url": "http://127.0.0.1:8000", "description": "Local loopback server"},
]
OPENAPI_EXTERNAL_DOCS = {"description": "Public API behavior contract", "url": "/redoc"}
API_KEY_AUTH_DESCRIPTION = "Authenticate with `Authorization: Bearer <token>`. The bearer token may be either a JWT access token from `/api/v1/auth/login` or a user-generated API key from Account Settings."


async def initialize_authentication():
    from backend.app.services.owner_auth import initialize_authentication as initialize

    await initialize()


def _augment_openapi_security(schema: dict) -> dict:
    components = schema.setdefault("components", {})
    security_schemes = components.setdefault("securitySchemes", {})
    for scheme in security_schemes.values():
        if not isinstance(scheme, dict):
            continue
        scheme_type = scheme.get("type")
        if scheme_type in {"oauth2", "http"}:
            description = scheme.get("description")
            if description:
                if API_KEY_AUTH_DESCRIPTION not in description:
                    scheme["description"] = f"{description}\n\n{API_KEY_AUTH_DESCRIPTION}"
            else:
                scheme["description"] = API_KEY_AUTH_DESCRIPTION

    return schema


async def _handle_api_event(event_type: str, data: dict) -> None:
    if event_type == EVENT_STORAGE_UPDATED:
        await sync_storage_state_from_event(data)
    elif event_type == EVENT_RELOAD_APP_CONFIG:
        await apply_saved_runtime_config()
        await rate_limit_store.reset()


async def _sync_initial_migration_pause() -> None:
    async with AsyncSessionLocal() as db:
        active = await db.scalar(
            select(StorageMigration.id)
            .where(StorageMigration.state.in_(("copying", "verifying", "cleanup")))
            .limit(1)
        )
    is_active = active is not None
    async with storage_gate.condition:
        if is_active:
            if not storage_gate.paused or not storage_gate.pending:
                storage_gate.pending = True
                storage_gate.paused = True
                storage_gate.invalidate_availability_cache()
                storage_gate.condition.notify_all()
        elif not storage_gate.migration_lock.locked() and (
            storage_gate.paused or storage_gate.pending
        ):
            storage_gate.pending = False
            storage_gate.paused = False
            storage_gate.invalidate_availability_cache()
            storage_gate.condition.notify_all()


async def _resync_api_state() -> None:
    await apply_saved_runtime_config()
    await rate_limit_store.reset()
    await reload_storage_config()
    storage_gate.invalidate_availability_cache()
    if not settings.demo_mode:
        await _sync_initial_migration_pause()


@asynccontextmanager
async def lifespan(_api: FastAPI):
    from backend.app.services.owner_auth import validate_auth_configuration

    validate_auth_configuration()
    logger.info("Application startup initiated")
    startup_started_at = time.perf_counter()
    worker_runtime: WorkerRuntime | None = None
    storage_lease = None
    ml_startup_state.reset()
    event_hub.add_handler(_handle_api_event)
    event_hub.add_connect_handler(_resync_api_state)
    try:
        logger.info("Startup phase: running database migrations")
        await init_db()
        logger.info("Startup phase complete: database migrations")
        logger.info("Startup phase: running database auto repair")
        await repair_database_after_migrations()
        logger.info("Startup phase complete: database auto repair")
        if settings.demo_mode:
            logger.info("Startup phase: sanitizing demo database")
            await sanitize_demo_database()
            logger.info("Startup phase complete: sanitizing demo database")
        await apply_saved_runtime_config()
        logger.info("Startup phase: initializing owner authentication")
        await initialize_authentication()
        logger.info("Startup phase complete: initializing owner authentication")
        await initialize_library()
        if not settings.demo_mode:
            await _sync_initial_migration_pause()
        await event_hub.start()
        if settings.demo_mode:
            logger.info("Demo mode enabled; ML services and background processing workers are disabled")
        elif settings.embedded_worker:
            storage_lease = await acquire_storage_lease()
            worker_runtime = await start_worker_runtime()
        else:
            logger.info("Embedded worker disabled (EMBEDDED_WORKER=false); API process skipping ML load and worker pool")
        logger.info("Application startup completed successfully")
        logger.info(
            "Application startup duration_seconds=%.2f",
            time.perf_counter() - startup_started_at,
        )
        yield
    except Exception:
        logger.exception("Application startup failed")
        raise
    finally:
        logger.info("Application shutdown initiated")
        await stop_worker_runtime(worker_runtime)
        await event_hub.stop()
        event_hub.remove_connect_handler(_resync_api_state)
        event_hub.remove_handler(_handle_api_event)
        await release_storage_lease(storage_lease)


api = FastAPI(
    title="Zukan",
    version=API_VERSION,
    description="Zukan API for authentication, media management, albums, tags, and administration. ",
    contact={"name": "starsbit", "url": "https://github.com/starsbit/"},
    openapi_tags=OPENAPI_TAGS,
    servers=OPENAPI_SERVERS,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
api.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@api.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()
    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000
        status_code = response.status_code if response is not None else 500
        logger.info(
            "HTTP %s %s -> %s %.2fms request_id=%s",
            request.method,
            request.url.path,
            status_code,
            elapsed_ms,
            request_id,
        )
        if response is not None:
            response.headers["x-request-id"] = request_id


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", str(uuid.uuid4()))


def _json_error_response(*, status_code: int, payload: dict, headers: dict[str, str] | None = None) -> JSONResponse:
    response_headers = dict(headers or {})
    request_id = payload.get("request_id")
    if isinstance(request_id, str) and request_id:
        response_headers.setdefault("x-request-id", request_id)
    return JSONResponse(status_code=status_code, content=payload, headers=response_headers or None)


@api.exception_handler(StorageUnavailable)
async def storage_unavailable_handler(request: Request, exc: StorageUnavailable) -> JSONResponse:
    logger.warning("Library I/O unavailable path=%s error=%s", request.url.path, exc)
    return JSONResponse(
        status_code=503, content={"detail": "Library storage is unavailable; check mount health and share ACLs"},
        headers={"Retry-After": "30"},
    )


@api.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    request_id = _request_id(request)
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    message = detail.get("message") or detail.get("detail") or "Request failed"
    payload = build_error_response(
        status_code=exc.status_code,
        code=detail.get("code", "app_error"),
        message=message,
        request_id=request_id,
        trace_id=request_id,
        details=detail.get("details"),
        fields=detail.get("fields"),
    )
    logger.warning(
        "AppError status=%s code=%s path=%s request_id=%s",
        exc.status_code,
        payload.get("code"),
        request.url.path,
        request_id,
    )
    return _json_error_response(status_code=exc.status_code, payload=payload)


@api.exception_handler(RequestValidationError)
async def request_validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    request_id = _request_id(request)
    fields = []
    for err in exc.errors():
        loc = [str(v) for v in err.get("loc", []) if v not in {"body", "query", "path", "header", "cookie"}]
        fields.append(
            {
                "field": ".".join(loc) if loc else "request",
                "message": err.get("msg", "Invalid value"),
                "type": err.get("type"),
            }
        )

    payload = build_error_response(
        status_code=422,
        code="validation_error",
        message="Request validation failed",
        request_id=request_id,
        trace_id=request_id,
        details={"error_count": len(fields)},
        fields=fields,
    )
    logger.warning(
        "ValidationError status=422 path=%s error_count=%s request_id=%s",
        request.url.path,
        len(fields),
        request_id,
    )
    return _json_error_response(status_code=422, payload=payload)


@api.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    request_id = _request_id(request)
    if isinstance(exc.detail, dict) and "code" in exc.detail:
        message = exc.detail.get("message") or exc.detail.get("detail") or "Request failed"
        payload = build_error_response(
            status_code=exc.status_code,
            code=exc.detail.get("code", "http_error"),
            message=message,
            request_id=request_id,
            trace_id=request_id,
            details=exc.detail.get("details"),
            fields=exc.detail.get("fields"),
        )
    else:
        payload = build_error_response(
            status_code=exc.status_code,
            code="http_error",
            message=str(exc.detail),
            request_id=request_id,
            trace_id=request_id,
        )
    log_fn = logger.error if exc.status_code >= 500 else logger.warning
    log_fn(
        "HTTPException status=%s code=%s path=%s request_id=%s",
        exc.status_code,
        payload.get("code"),
        request.url.path,
        request_id,
    )
    return _json_error_response(status_code=exc.status_code, payload=payload, headers=exc.headers)


@api.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = _request_id(request)
    logger.exception(
        "Unhandled exception path=%s method=%s request_id=%s",
        request.url.path,
        request.method,
        request_id,
    )
    payload = build_error_response(
        status_code=500,
        code="internal_server_error",
        message="Internal server error",
        request_id=request_id,
        trace_id=request_id,
    )
    return _json_error_response(status_code=500, payload=payload)


v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(auth.router)
v1_router.include_router(users.router)
v1_router.include_router(config.router)
v1_router.include_router(lookalikes.router)
v1_router.include_router(media.router)
v1_router.include_router(tags.router)
v1_router.include_router(albums.router)
v1_router.include_router(admin.router)
v1_router.include_router(storage.router)
v1_router.include_router(batches.router)
v1_router.include_router(notifications.router)
v1_router.include_router(events.router)
api.include_router(v1_router)


@api.get("/openapi.json", include_in_schema=False)
async def openapi_schema(_: User = Depends(docs_user)):
    if api.openapi_schema is None:
        try:
            schema = get_openapi(
                title=api.title,
                version=api.version,
                description=api.description,
                routes=api.routes,
                tags=OPENAPI_TAGS,
                servers=OPENAPI_SERVERS,
                terms_of_service=api.terms_of_service,
                contact=api.contact,
                license_info=api.license_info,
            )
            schema["externalDocs"] = OPENAPI_EXTERNAL_DOCS
            schema = _augment_openapi_security(schema)
            api.openapi_schema = jsonable_encoder(schema)
        except Exception:
            logger.exception("Failed to generate OpenAPI schema")
            raise
    return JSONResponse(content=api.openapi_schema)


@api.get("/docs", include_in_schema=False)
async def swagger_ui(_: User = Depends(docs_user)):
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title=f"{api.title} - Swagger UI",
        oauth2_redirect_url="/docs/oauth2-redirect",
    )


@api.get("/docs/oauth2-redirect", include_in_schema=False)
async def swagger_ui_redirect(_: User = Depends(docs_user)):
    return get_swagger_ui_oauth2_redirect_html()


@api.get("/redoc", include_in_schema=False)
async def redoc_ui(_: User = Depends(docs_user)):
    return get_redoc_html(
        openapi_url="/openapi.json",
        title=f"{api.title} - ReDoc",
    )


api.add_middleware(StorageMiddleware)
from starlette.middleware.sessions import SessionMiddleware

api.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="zukan_oidc",
    max_age=600,
    same_site="lax",
    https_only=settings.oidc_callback_url.startswith("https:"),
)

if settings.demo_mode:
    api.middleware("http")(demo_read_only_middleware)
