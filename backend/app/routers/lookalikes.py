import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.models.auth import User
from backend.app.routers.deps import current_user
from backend.app.schemas import (
    AUTHENTICATED_ERROR_RESPONSES,
    BulkResult,
    LookalikeGroupPage,
    LookalikeIgnoreRequest,
    LookalikeKeepRequest,
    LookalikeKeepResult,
    StackCreateRequest,
    StackRead,
    error_responses,
)
from backend.app.services.lookalikes import (
    DEFAULT_MAX_DISTANCE,
    MAX_DISTANCE_LIMIT,
    LookalikeService,
)

router = APIRouter(
    prefix="/media", tags=["lookalikes"], responses=AUTHENTICATED_ERROR_RESPONSES
)


@router.get(
    "/lookalikes",
    response_model=LookalikeGroupPage,
    summary="List Look-alike Groups",
    description=(
        "Groups of media whose perceptual hashes are within `max_distance` bits: "
        "duplicates (re-encodes, resizes, the same post saved twice) and variant sets "
        "(the same CG or sprite with another expression). Biggest groups first. "
        "Stacked variants are represented by their stack cover; pairs marked as "
        "not duplicates are never linked."
    ),
)
async def list_lookalikes(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    max_distance: int = Query(default=DEFAULT_MAX_DISTANCE, ge=0, le=MAX_DISTANCE_LIMIT),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    return await LookalikeService(db).list_groups(
        user, offset=offset, limit=limit, max_distance=max_distance
    )


@router.post(
    "/lookalikes/keep",
    response_model=LookalikeKeepResult,
    summary="Keep One Copy",
    description=(
        "Move `trash_ids` to the trash. Their albums, favorite, stacked variants and "
        "sources are first carried over to the first media in `keep_ids`."
    ),
    responses=error_responses(404, 422),
)
async def keep_lookalikes(
    body: LookalikeKeepRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    return await LookalikeService(db).keep(user, body.keep_ids, body.trash_ids)


@router.post(
    "/lookalikes/ignore",
    response_model=BulkResult,
    summary="Mark As Not Duplicates",
    description="Remember that these media are different pictures, so they are never grouped together again.",
    responses=error_responses(422),
)
async def ignore_lookalikes(
    body: LookalikeIgnoreRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    pairs = await LookalikeService(db).ignore(body.media_ids)
    return BulkResult(processed=pairs, skipped=0)


@router.post(
    "/stacks",
    response_model=StackRead,
    summary="Stack Variants",
    description=(
        "Stack `media_ids` under `cover_id`. Stacked media are hidden from browsing and "
        "search while the cover is active and show up in the cover's stack instead. "
        "Existing stacks of the members are merged into the new one."
    ),
    responses=error_responses(404, 422),
)
async def create_stack(
    body: StackCreateRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    return await LookalikeService(db).create_stack(user, body.cover_id, body.media_ids)


@router.get(
    "/{media_id:uuid}/stack",
    response_model=StackRead,
    summary="Get Stack",
    description="The stack a media belongs to (as cover or variant): cover first, then the variants.",
    responses=error_responses(404),
)
async def get_stack(
    media_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    return await LookalikeService(db).get_stack(user, media_id)


@router.delete(
    "/{media_id:uuid}/stack",
    response_model=BulkResult,
    summary="Unstack",
    description="For a stack cover, dissolve the whole stack; for a stacked variant, take just it out.",
    responses=error_responses(404),
)
async def unstack(
    media_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    changed = await LookalikeService(db).unstack(user, media_id)
    return BulkResult(processed=changed, skipped=0)
