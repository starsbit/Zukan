from __future__ import annotations

from pathlib import Path
from typing import Any
import urllib.parse
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors.error import AppError
from backend.app.errors.media import (
    poster_not_available,
    preview_not_available,
    thumbnail_not_available,
)
from backend.app.models.auth import User
from backend.app.models.media import MediaType
from backend.app.routers.deps import get_current_user_for_media_asset
from backend.app.schemas import error_responses
from backend.app.services.media.query import MediaQueryService
from backend.app.services.storage_gate import storage_gate
from backend.app.storage.filesystem import StorageUnavailable
from backend.app.storage.io import run_storage_read_io
from backend.app.utils.library_paths import resolve_media_path, root_path

ASSET_CACHE_CONTROL = "private, max-age=86400, stale-while-revalidate=604800"
IMMUTABLE_ASSET_CACHE_CONTROL = "private, max-age=31536000, immutable"
FALLBACK_ASSET_CACHE_CONTROL = "private, max-age=300"

router = APIRouter()


def _mark_storage_unavailable() -> None:
    storage_gate.invalidate_availability_cache()
    storage_gate.available = False


def _verify_storage_on_error() -> None:
    from backend.app.services.library_storage import storage_available

    try:
        available = storage_available()
    except StorageUnavailable:
        available = False
    if not available:
        _mark_storage_unavailable()
        raise HTTPException(
            status_code=503,
            detail="Library storage is unavailable; metadata is retained",
        )


def _media_asset_path(value: str, *, check_storage: bool = True):
    if check_storage and settings.library_paths_relative:
        _verify_storage_on_error()
    try:
        path = resolve_media_path(value)
        if not path.is_file():
            if not check_storage and settings.library_paths_relative:
                _verify_storage_on_error()
            raise HTTPException(404, "Media file is unavailable; metadata is retained")
        return path
    except HTTPException:
        raise
    except StorageUnavailable as exc:
        _mark_storage_unavailable()
        raise HTTPException(503, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(
            503, "Library file is not readable; check share ACLs"
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            404, "Media file is unavailable; metadata is retained"
        ) from exc
    except OSError as exc:
        if not check_storage and settings.library_paths_relative:
            _verify_storage_on_error()
        raise HTTPException(
            404, "Media file is unavailable; metadata is retained"
        ) from exc


def build_asset_etag(media: Any, variant: str) -> str | None:
    media_id = getattr(media, "id", None)
    version = getattr(media, "version", None)
    if media_id is None or version is None:
        return None
    return f'"{media_id}-{version}-{variant}"'


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.removeprefix("W/").strip()
    for candidate in if_none_match.split(","):
        token = candidate.strip()
        if token == "*":
            return True
        if token.removeprefix("W/").strip() == target:
            return True
    return False


def _cache_control_header(request: Request, *, is_fallback: bool = False) -> str:
    if is_fallback:
        return FALLBACK_ASSET_CACHE_CONTROL
    if request.query_params.get("v"):
        return IMMUTABLE_ASSET_CACHE_CONTROL
    return ASSET_CACHE_CONTROL


def _poster_media_type(rel_path: str) -> str:
    return "image/webp" if rel_path.lower().endswith(".webp") else "image/png"


async def _serve_media_asset(
    request: Request,
    media: Any,
    rel_path: str,
    *,
    media_type: str,
    variant: str,
    is_fallback: bool = False,
) -> Response:
    headers: dict[str, str] = {
        "Cache-Control": _cache_control_header(request, is_fallback=is_fallback)
    }
    etag = build_asset_etag(media, variant)
    if etag is not None:
        headers["ETag"] = etag
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    check_storage = not getattr(request.state, "storage_validated", False)
    path = await run_storage_read_io(
        _media_asset_path, rel_path, check_storage=check_storage
    )
    if settings.x_accel_redirect_enabled and settings.library_paths_relative:
        rel_key = str(path.relative_to(root_path())).replace("\\", "/")
        prefix = settings.x_accel_redirect_prefix.rstrip("/")
        filename = (
            getattr(media, "original_filename", None)
            or getattr(media, "filename", None)
            or Path(rel_key).name
        )
        quoted_name = urllib.parse.quote(str(filename), safe="")
        headers["X-Accel-Redirect"] = (
            f"{prefix}/{urllib.parse.quote(rel_key, safe='/')}"
        )
        headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quoted_name}"
        return Response(status_code=200, media_type=media_type, headers=headers)
    return FileResponse(path, media_type=media_type, headers=headers)


@router.get(
    "/asset-session",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Check Media Asset Access",
    description="Answers 204 when the caller may load media assets. Used by the bundled nginx to serve thumbnails and previews from disk.",
    responses={204: {"description": "Access granted."}, **error_responses(401)},
)
async def check_asset_session(
    _: User = Depends(get_current_user_for_media_asset),
) -> None:
    return None


@router.get(
    "/{media_id:uuid}/file",
    summary="Download Original Media",
    description="Download the original uploaded media binary.",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
            "description": "Original media file.",
        },
        304: {"description": "Not Modified."},
        **error_responses(403, 404),
    },
)
async def get_media_file(
    media_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user_for_media_asset),
    db: AsyncSession = Depends(get_db),
):
    media = await MediaQueryService(db).get_visible_media(media_id, user)
    return await _serve_media_asset(
        request,
        media,
        media.filepath,
        media_type=media.mime_type,
        variant="file",
    )


@router.get(
    "/{media_id:uuid}/preview",
    summary="Download Media Preview",
    description="Download a generated display preview image, falling back cleanly if not yet generated.",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "image/webp": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
            "description": "Display preview image.",
        },
        304: {"description": "Not Modified."},
        **error_responses(403, 404),
    },
)
async def get_media_preview(
    media_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user_for_media_asset),
    db: AsyncSession = Depends(get_db),
):
    media = await MediaQueryService(db).get_visible_media(media_id, user)
    preview_rel = getattr(media, "preview_path", None)
    if preview_rel:
        return await _serve_media_asset(
            request,
            media,
            preview_rel,
            media_type="image/webp",
            variant="preview",
            is_fallback=False,
        )

    media_type_val = getattr(media.media_type, "value", media.media_type)
    if media_type_val == MediaType.IMAGE.value:
        return await _serve_media_asset(
            request,
            media,
            media.filepath,
            media_type=media.mime_type or "application/octet-stream",
            variant="preview-fallback",
            is_fallback=True,
        )

    poster_rel = getattr(media, "poster_path", None)
    if poster_rel:
        return await _serve_media_asset(
            request,
            media,
            poster_rel,
            media_type=_poster_media_type(poster_rel),
            variant="preview-fallback",
            is_fallback=True,
        )

    thumb_rel = getattr(media, "thumbnail_path", None)
    if thumb_rel:
        return await _serve_media_asset(
            request,
            media,
            thumb_rel,
            media_type="image/webp",
            variant="preview-fallback",
            is_fallback=True,
        )

    if media_type_val == MediaType.GIF.value:
        return await _serve_media_asset(
            request,
            media,
            media.filepath,
            media_type=media.mime_type or "image/gif",
            variant="preview-fallback",
            is_fallback=True,
        )

    raise AppError(
        status_code=404,
        code=preview_not_available,
        detail="Preview not available",
    )


@router.get(
    "/{media_id:uuid}/thumbnail",
    summary="Download Media Thumbnail",
    description="Download a generated thumbnail for supported media.",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "image/webp": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
            "description": "WebP thumbnail image.",
        },
        304: {"description": "Not Modified."},
        **error_responses(403, 404),
    },
)
async def get_media_thumbnail(
    media_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user_for_media_asset),
    db: AsyncSession = Depends(get_db),
):
    media = await MediaQueryService(db).get_visible_media(media_id, user)
    if not media.thumbnail_path:
        raise AppError(
            status_code=404,
            code=thumbnail_not_available,
            detail="Thumbnail not available",
        )
    return await _serve_media_asset(
        request,
        media,
        media.thumbnail_path,
        media_type="image/webp",
        variant="thumbnail",
    )


@router.get(
    "/{media_id:uuid}/poster",
    summary="Download Media Poster",
    description="Download a generated poster image for animated media when available.",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "image/webp": {
                    "schema": {"type": "string", "format": "binary"}
                },
                "image/png": {
                    "schema": {"type": "string", "format": "binary"}
                },
            },
            "description": "Poster image.",
        },
        304: {"description": "Not Modified."},
        **error_responses(403, 404),
    },
)
async def get_media_poster(
    media_id: uuid.UUID,
    request: Request,
    user: User = Depends(get_current_user_for_media_asset),
    db: AsyncSession = Depends(get_db),
):
    media = await MediaQueryService(db).get_visible_media(media_id, user)
    if not media.poster_path:
        raise AppError(
            status_code=404,
            code=poster_not_available,
            detail="Poster not available",
        )
    return await _serve_media_asset(
        request,
        media,
        media.poster_path,
        media_type=_poster_media_type(media.poster_path),
        variant="poster",
    )
