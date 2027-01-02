"""
This file contains a bunch of filters for SQL building.
Its in the repository domain because it relates closely to SQL related logic.
"""

import re
from datetime import datetime, timedelta, timezone
from sqlalchemy import exists, extract, func, or_, select
from sqlalchemy.orm import aliased
from backend.app.config import settings
from backend.app.models.auth import User
from backend.app.models.media import Media, MediaTag, MediaType
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.models.tags import Tag
from backend.app.schemas import (
    MediaMetadataFilter,
    NsfwFilter,
    SensitiveFilter,
    TagFilterMode,
)
from backend.app.utils.media_classification import (
    effective_nsfw_expr,
    effective_sensitive_expr,
)
from backend.app.utils.search import (
    normalize_character_name_search,
    normalize_metadata_search,
    normalized_token_sequence_like_patterns,
)


def captured_timestamp_expr():
    return func.coalesce(Media.captured_at, Media.uploaded_at)


def uploaded_timestamp_expr():
    return Media.uploaded_at


def apply_tag_filters(stmt, tags: list[str] | None, exclude_tags: list[str] | None, mode: TagFilterMode):
    if tags:
        tag_conditions = _tag_name_conditions(tags)
        if mode == TagFilterMode.AND:
            for condition in tag_conditions:
                subq = select(MediaTag.media_id).join(Tag).where(condition)
                stmt = stmt.where(Media.id.in_(subq))
        elif tag_conditions:
            subq = select(MediaTag.media_id).join(Tag).where(or_(*tag_conditions))
            stmt = stmt.where(Media.id.in_(subq))
    if exclude_tags:
        exclude_conditions = _tag_name_conditions(exclude_tags)
        if exclude_conditions:
            subq = select(MediaTag.media_id).join(Tag).where(or_(*exclude_conditions))
            stmt = stmt.where(~Media.id.in_(subq))
    return stmt


def apply_character_name_filter(stmt, character_names: list[str] | None, mode: TagFilterMode = TagFilterMode.AND):
    return _apply_entity_name_filter(stmt, MediaEntityType.character, character_names, mode)


def apply_series_name_filter(stmt, series_names: list[str] | None, mode: TagFilterMode = TagFilterMode.AND):
    return _apply_entity_name_filter(stmt, MediaEntityType.series, series_names, mode)


def apply_ocr_text_filter(stmt, ocr_text: str | None):
    if ocr_text and ocr_text.strip():
        term = ocr_text.strip().lower()
        exact_match = Media.ocr_searchable.contains(term, autoescape=True)
        alnum_term = re.sub(r"[^a-z0-9]+", "", term)
        if len(alnum_term) >= 4:
            return stmt.where(
                or_(
                    exact_match,
                    Media.ocr_searchable.bool_op("%>")(term),
                )
            )
        return stmt.where(exact_match)
    return stmt


def stacked_under_active_cover_expr():
    """True for a stacked variant whose stack cover is still active."""
    cover = aliased(Media)
    return exists(
        select(cover.id).where(cover.id == Media.stack_id, cover.deleted_at.is_(None))
    )


def apply_stack_filter(stmt):
    """Hide stacked variants; they are reached through their stack's cover."""
    return stmt.where(or_(Media.stack_id.is_(None), ~stacked_under_active_cover_expr()))


def apply_media_type_filters(stmt, media_type_filter: list[str] | None):
    if not media_type_filter:
        return stmt
    valid_values = [MediaType(value) for value in media_type_filter]
    return stmt.where(Media.media_type.in_(valid_values))


def apply_captured_at_filters(stmt, metadata: MediaMetadataFilter):
    captured_at = captured_timestamp_expr()
    range_bounds = _date_part_range(
        metadata.captured_year,
        metadata.captured_month,
        metadata.captured_day,
    )
    if range_bounds is not None:
        start, end = range_bounds
        stmt = stmt.where(captured_at >= start, captured_at < end)
    else:
        if metadata.captured_month is not None:
            stmt = stmt.where(extract("month", captured_at) == metadata.captured_month)
        if metadata.captured_day is not None:
            stmt = stmt.where(extract("day", captured_at) == metadata.captured_day)
    if metadata.captured_after is not None:
        stmt = stmt.where(captured_at >= metadata.captured_after)
    if metadata.captured_before is not None:
        stmt = stmt.where(captured_at <= metadata.captured_before)
    if metadata.captured_before_year is not None:
        stmt = stmt.where(captured_at < datetime(metadata.captured_before_year, 1, 1, tzinfo=timezone.utc))
    return stmt


def apply_uploaded_at_filters(stmt, metadata: MediaMetadataFilter):
    uploaded_at = uploaded_timestamp_expr()
    range_bounds = _date_part_range(
        metadata.uploaded_year,
        metadata.uploaded_month,
        metadata.uploaded_day,
    )
    if range_bounds is not None:
        start, end = range_bounds
        stmt = stmt.where(uploaded_at >= start, uploaded_at < end)
    else:
        if metadata.uploaded_month is not None:
            stmt = stmt.where(extract("month", uploaded_at) == metadata.uploaded_month)
        if metadata.uploaded_day is not None:
            stmt = stmt.where(extract("day", uploaded_at) == metadata.uploaded_day)
    if metadata.uploaded_after is not None:
        stmt = stmt.where(uploaded_at >= metadata.uploaded_after)
    if metadata.uploaded_before is not None:
        stmt = stmt.where(uploaded_at <= metadata.uploaded_before)
    if metadata.uploaded_before_year is not None:
        stmt = stmt.where(uploaded_at < datetime(metadata.uploaded_before_year, 1, 1, tzinfo=timezone.utc))
    return stmt


def _date_part_range(year: int | None, month: int | None, day: int | None) -> tuple[datetime, datetime] | None:
    if year is None:
        return None

    start_month = month or 1
    start_day = day or 1
    start = datetime(year, start_month, start_day, tzinfo=timezone.utc)
    if day is not None:
        return start, start + timedelta(days=1)
    if month is not None:
        if month == 12:
            return start, datetime(year + 1, 1, 1, tzinfo=timezone.utc)
        return start, datetime(year, month + 1, 1, tzinfo=timezone.utc)
    return start, datetime(year + 1, 1, 1, tzinfo=timezone.utc)


def apply_nsfw_list_filter(stmt, user: User, nsfw: NsfwFilter):
    nsfw_expr = effective_nsfw_expr()
    if settings.demo_mode:
        return stmt.where(nsfw_expr.is_(False))
    if nsfw == NsfwFilter.DEFAULT:
        if not user.show_nsfw:
            stmt = stmt.where(nsfw_expr.is_(False))
        return stmt
    if nsfw == NsfwFilter.ONLY:
        return stmt.where(nsfw_expr.is_(True))
    return stmt


def apply_sensitive_list_filter(stmt, user: User, sensitive: SensitiveFilter):
    sensitive_expr = effective_sensitive_expr()
    if settings.demo_mode:
        return stmt.where(sensitive_expr.is_(False))
    if sensitive == SensitiveFilter.DEFAULT:
        if not user.show_sensitive:
            stmt = stmt.where(sensitive_expr.is_(False))
        return stmt
    if sensitive == SensitiveFilter.ONLY:
        return stmt.where(sensitive_expr.is_(True))
    return stmt


def _tag_name_conditions(tags: list[str]) -> list:
    conditions = []
    for tag_name in tags:
        cleaned = tag_name.strip()
        normalized = normalize_metadata_search(cleaned)
        if normalized:
            conditions.append(or_(Tag.name == cleaned, Tag.normalized_name == normalized))
        elif cleaned:
            conditions.append(_same_name(Tag.name, cleaned))
    return conditions


def _same_name(column, name: str):
    """Match a name that normalizes to nothing ("初音ミク", "^_^") by its own spelling."""
    return or_(column == name, func.lower(column) == func.lower(name))


def _apply_entity_name_filter(stmt, entity_type: MediaEntityType, names: list[str] | None, mode: TagFilterMode):
    queries = [name.strip() for name in (names or []) if name is not None and name.strip()]
    if not queries:
        return stmt

    def matches_query(name: str):
        query = normalize_character_name_search(name)
        if not query:
            return _same_name(MediaEntity.name, name)
        return or_(
            MediaEntity.normalized_name == query,
            *[
                MediaEntity.normalized_name.like(pattern, escape="\\")
                for pattern in normalized_token_sequence_like_patterns(query)
            ],
        )

    if mode == TagFilterMode.OR:
        subq = select(MediaEntity.media_id).where(
            MediaEntity.entity_type == entity_type,
            or_(*[matches_query(query) for query in queries]),
        )
        return stmt.where(Media.id.in_(subq))

    for query in queries:
        subq = select(MediaEntity.media_id).where(
            MediaEntity.entity_type == entity_type,
            matches_query(query),
        )
        stmt = stmt.where(Media.id.in_(subq))
    return stmt
