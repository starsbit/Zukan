import asyncio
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
from backend.app.errors.error import AppError, build_error_response
from backend.app.database import AsyncSessionLocal, init_db  # noqa: F401
from backend.app.config import settings
from backend.app.demo import demo_read_only_middleware
from backend.app.demo_sanitize import sanitize_demo_database
from backend.app.logging_config import configure_logging
from backend.app.models.auth import User
from backend.app.storage.filesystem import StorageUnavailable
from backend.app.services.storage_gate import StorageMiddleware
from backend.app.services.library_storage import (
    initialize_library,
    library_worker,
    resume_migrations,
    job_tasks,
    acquire_storage_lease,
    release_storage_lease,
)
from backend.app.routers import storage
from backend.app.routers import (
    admin,
    albums,
    auth,
    batches,
    config,
    media,
    notifications,
    tags,
    users,
)
from backend.app.routers.deps import docs_user
from backend.app.services.media import set_tag_queue
from backend.app.services.embedding_backfill import set_embedding_backfill_queue
from backend.app.services.media.processing import MediaProcessingService  # noqa: F401
from backend.app.services.media.upload import MediaUploadService  # noqa: F401
from backend.app.services.database_repair import repair_database_after_migrations
from backend.app.services.tagger_settings import load_saved_tagger_backend  # noqa: F401
from backend.app.ml.tagger import tagger
from backend.app.ml.embedding import embedding_backend  # noqa: F401
from backend.app.ml.ocr import ocr_backend  # noqa: F401
from backend.app.services.library_classification import MediaLibraryEnrichmentService  # noqa: F401
from backend.app.workers.media_workers import (
    _MlStartupState,  # noqa: F401
    _initialize_ml_services,
    _mark_tagging_job_failed,  # noqa: F401
    _recover_pending_embedding_backfill_jobs,
    _recover_pending_media_jobs,
    _retry_failed_media_jobs,  # noqa: F401
    _run_library_enrichment_after_post_tag,  # noqa: F401
    embedding_backfill_queue,
    embedding_backfill_worker,
    failed_tagging_retry_worker,
    ml_startup_state,
    post_tag_queue,  # noqa: F401
    post_tag_worker,
    preview_backfill_worker,
    tag_queue,
    tagging_worker,
    trash_purge_worker,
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


@asynccontextmanager
async def lifespan(_api: FastAPI):
    from backend.app.services.owner_auth import validate_auth_configuration

    validate_auth_configuration()
    logger.info("Application startup initiated")
    startup_started_at = time.perf_counter()
    workers: list[asyncio.Task] = []
    post_tag_workers: list[asyncio.Task] = []
    embedding_workers: list[asyncio.Task] = []
    purge_worker: asyncio.Task | None = None
    failed_retry_worker: asyncio.Task | None = None
    preview_worker: asyncio.Task | None = None
    ml_worker: asyncio.Task | None = None
    storage_worker: asyncio.Task | None = None
    storage_lease = None
    ml_startup_state.reset()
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
        logger.info("Startup phase: initializing owner authentication")
        await initialize_authentication()
        logger.info("Startup phase complete: initializing owner authentication")
        storage_lease = await acquire_storage_lease()
        await initialize_library()
        if not settings.demo_mode:
            await resume_migrations()
        storage.media_queue = tag_queue
        storage_worker = asyncio.create_task(library_worker(tag_queue))
        set_tag_queue(tag_queue)
        set_embedding_backfill_queue(embedding_backfill_queue)
        if settings.demo_mode:
            logger.info("Demo mode enabled; ML services and background processing workers are disabled")
        else:
            logger.info("Startup phase: scheduling background ML initialization")
            ml_worker = asyncio.create_task(_initialize_ml_services())
            logger.info("Startup phase complete: scheduling background ML initialization")
            recovered_count = await _recover_pending_media_jobs(tag_queue)
            recovered_embedding_count = await _recover_pending_embedding_backfill_jobs(
                embedding_backfill_queue
            )
            workers = [
                asyncio.create_task(tagging_worker())
                for _ in range(settings.tagging_worker_count)
            ]
            post_tag_workers = [
                asyncio.create_task(post_tag_worker())
                for _ in range(settings.post_tag_worker_count)
            ]
            embedding_workers = [asyncio.create_task(embedding_backfill_worker())]
            purge_worker = asyncio.create_task(trash_purge_worker())
            failed_retry_worker = asyncio.create_task(failed_tagging_retry_worker())
            preview_worker = asyncio.create_task(preview_backfill_worker())
            logger.info(
                "Background tagging workers started count=%s", settings.tagging_worker_count
            )
            logger.info(
                "Background post-tag workers started count=%s",
                settings.post_tag_worker_count,
            )
            logger.info("Background embedding backfill worker started count=1")
            if recovered_count:
                logger.info(
                    "Recovered %s pending media jobs after startup", recovered_count
                )
            if recovered_embedding_count:
                logger.info(
                    "Recovered %s pending embedding backfill jobs after startup",
                    recovered_embedding_count,
                )
            logger.info("Background trash purge worker started")
            logger.info("Background failed tagging retry worker started")
            logger.info("Background preview backfill worker started")
        logger.info(
            "Application startup completed successfully; ML initialization continues in background"
        )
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
        storage_tasks = list(job_tasks) + ([storage_worker] if storage_worker else [])
        for task in storage_tasks:
            task.cancel()
        for task in storage_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        for w in workers:
            w.cancel()
        for w in post_tag_workers:
            w.cancel()
        for w in embedding_workers:
            w.cancel()
        if purge_worker is not None:
            purge_worker.cancel()
        if failed_retry_worker is not None:
            failed_retry_worker.cancel()
        if preview_worker is not None:
            preview_worker.cancel()
        if ml_worker is not None:
            ml_worker.cancel()
        await tagger.shutdown()
        for w in workers:
            try:
                await w
            except asyncio.CancelledError:
                pass
        for w in post_tag_workers:
            try:
                await w
            except asyncio.CancelledError:
                pass
        for w in embedding_workers:
            try:
                await w
            except asyncio.CancelledError:
                pass
        if workers:
            logger.info("Background tagging workers stopped count=%s", len(workers))
        if post_tag_workers:
            logger.info(
                "Background post-tag workers stopped count=%s", len(post_tag_workers)
            )
        if purge_worker is not None:
            try:
                await purge_worker
            except asyncio.CancelledError:
                logger.info("Background trash purge worker stopped")
        if failed_retry_worker is not None:
            try:
                await failed_retry_worker
            except asyncio.CancelledError:
                logger.info("Background failed tagging retry worker stopped")
        if preview_worker is not None:
            try:
                await preview_worker
            except asyncio.CancelledError:
                logger.info("Background preview backfill worker stopped")
        if ml_worker is not None:
            try:
                await ml_worker
            except asyncio.CancelledError:
                logger.info("Background ML startup task stopped")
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
v1_router.include_router(media.router)
v1_router.include_router(tags.router)
v1_router.include_router(albums.router)
v1_router.include_router(admin.router)
v1_router.include_router(storage.router)
v1_router.include_router(batches.router)
v1_router.include_router(notifications.router)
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
