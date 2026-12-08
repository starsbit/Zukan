from datetime import datetime, timezone
import uuid
from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.config import get_runtime_config
from backend.app.database import get_db
from backend.app.errors.error import AppError
from backend.app.errors.tagger import tagger_switch_unavailable
from backend.app.models.background_jobs import BackgroundJobType
from backend.app.repositories.background_jobs import BackgroundJobRepository
from backend.app.routers.deps import admin_user
from backend.app.schemas import (
    ADMIN_ERROR_RESPONSES,
    AdminAppConfigRead,
    AdminAppConfigUpdate,
    AdminEmbeddingBackfillResponse,
    AdminEmbeddingBackfillStatus,
    AdminLibraryClassificationMetricsResponse,
    AdminStatsResponse,
    AdminTaggerStatus,
    AdminTaggerUpdate,
    TaggingJobQueuedResponse,
    error_responses,
)
from backend.app.services.admin import AdminService
from backend.app.services.background_jobs import JOBS_CHANNEL, enqueue_job
from backend.app.services.events import (
    EVENT_RELOAD_APP_CONFIG,
    EVENT_TAGGER_UPDATED,
    publish_event,
)
from backend.app.services.tagger_settings import (
    build_tagger_status_payload,
    get_app_settings_row,
    get_or_create_app_settings,
    save_runtime_config_overrides,
    tagger_event_payload,
)
from backend.app.utils.rate_limit import rate_limit_store

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(admin_user)],
    responses=ADMIN_ERROR_RESPONSES,
)


@router.get("/app-config", response_model=AdminAppConfigRead)
async def get_app_config() -> AdminAppConfigRead:
    return AdminAppConfigRead(**get_runtime_config())


@router.patch("/app-config", response_model=AdminAppConfigRead)
async def update_app_config(
    body: AdminAppConfigUpdate,
    db: AsyncSession = Depends(get_db),
) -> AdminAppConfigRead:
    changes = body.model_dump(exclude_none=True)
    next_config = await save_runtime_config_overrides(db, changes)
    await rate_limit_store.reset()
    await BackgroundJobRepository(db).notify_channel(JOBS_CHANNEL, "reload_app_config")
    await publish_event(db, EVENT_RELOAD_APP_CONFIG, next_config)
    await db.commit()
    return AdminAppConfigRead(**next_config)


@router.get("/tagger", response_model=AdminTaggerStatus)
async def get_tagger_status(
    db: AsyncSession = Depends(get_db),
) -> AdminTaggerStatus:
    row = await get_app_settings_row(db)
    return AdminTaggerStatus(**build_tagger_status_payload(row))


@router.put(
    "/tagger",
    response_model=AdminTaggerStatus,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(409),
)
async def set_tagger(
    body: AdminTaggerUpdate,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AdminTaggerStatus:
    row = await get_or_create_app_settings(db, for_update=True)
    current_payload = build_tagger_status_payload(row)
    if current_payload["status"] == "loading":
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code=tagger_switch_unavailable,
            detail="The tagger is still loading. Try again when it has finished.",
        )
    if (
        body.backend.value == current_payload["active"]
        and current_payload["status"] == "ready"
    ):
        response.status_code = status.HTTP_200_OK
        return AdminTaggerStatus(**current_payload)

    row.tagger_status = "loading"
    row.tagger_target_backend = body.backend.value
    row.tagger_error = None
    row.tagger_updated_at = datetime.now(timezone.utc)
    await enqueue_job(
        db,
        BackgroundJobType.RELOAD_TAGGER,
        payload={"backend": body.backend.value},
        dedupe_key="reload_tagger",
        priority=20,
        max_attempts=1,
    )
    next_payload = build_tagger_status_payload(row)
    await publish_event(db, EVENT_TAGGER_UPDATED, tagger_event_payload(row))
    await db.commit()
    return AdminTaggerStatus(**next_payload)


@router.get("/stats", response_model=AdminStatsResponse)
async def admin_stats(
    db: AsyncSession = Depends(get_db),
):
    return await AdminService(db).get_admin_stats()


@router.post(
    "/tagging-jobs",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TaggingJobQueuedResponse,
    responses=error_responses(404),
)
async def retag_all(db: AsyncSession = Depends(get_db)):
    queued = await AdminService(db).retag_all_media()
    return {"queued": queued}


@router.post(
    "/embedding-backfill",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AdminEmbeddingBackfillResponse,
    responses=error_responses(404),
)
async def start_embedding_backfill(db: AsyncSession = Depends(get_db)):
    return await AdminService(db).start_embedding_backfill()


@router.get(
    "/embedding-backfills/{batch_id}",
    response_model=AdminEmbeddingBackfillStatus,
    responses=error_responses(404),
)
async def get_embedding_backfill_status(
    batch_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
):
    return await AdminService(db).get_embedding_backfill_status(batch_id)


@router.get(
    "/library-classification-metrics",
    response_model=AdminLibraryClassificationMetricsResponse,
    responses=error_responses(404),
)
async def get_library_classification_metrics(
    model_version: str | None = Query(default=None, max_length=64),
    db: AsyncSession = Depends(get_db),
):
    return await AdminService(db).get_library_classification_metrics(
        model_version=model_version
    )
