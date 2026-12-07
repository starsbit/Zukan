from __future__ import annotations
from datetime import datetime, timezone
from unittest.mock import AsyncMock
import pytest
from backend.app.models.media import Media
from backend.app.schemas import MediaListState, MediaMetadataFilter, NsfwFilter, SensitiveFilter, TagFilterMode
from backend.app.services.media.query import MediaQueryService
from backend.app.utils.pagination import decode_cursor

@pytest.fixture
def service(fake_db):
    return MediaQueryService(fake_db)

def test_filter_by_trashed_state(service, media):
    media.deleted_at = None
    assert service._filter_by_trashed_state(media, True) is None

    media.deleted_at = datetime.now(timezone.utc)
    assert service._filter_by_trashed_state(media, False) is None

    assert service._filter_by_trashed_state(media, None) is media

def test_build_next_cursor_round_trips(service, media):
    media.uploaded_at = datetime.now(timezone.utc)
    media.captured_at = None
    cursor = service._build_next_cursor([media], True, "uploaded_at")

    assert cursor is not None
    decoded = decode_cursor(cursor, "uploaded_at")
    assert decoded is not None
    assert decoded[1] == media.id

def test_get_sort_column_rejects_unsupported(service):
    with pytest.raises(ValueError):
        service._get_sort_column("bad_field")

def test_build_order_expressions_returns_two_terms(service):
    asc = service._build_order_expressions(Media.uploaded_at, "asc")
    desc = service._build_order_expressions(Media.uploaded_at, "desc")

    assert len(asc) == 2
    assert len(desc) == 2

def test_apply_status_filter_supports_csv_and_any(service):
    stmt = service._apply_status_filter(service._build_base_list_stmt(), "done,any,failed")

    params = stmt.compile().params
    assert "tagging_status_1" in params
    assert params["tagging_status_1"] == ["done", "failed"]

def test_media_metadata_filter_rejects_invalid_uploaded_range():
    with pytest.raises(ValueError):
        MediaMetadataFilter(
            uploaded_after=datetime(2026, 4, 2, tzinfo=timezone.utc),
            uploaded_before=datetime(2026, 4, 1, tzinfo=timezone.utc),
        )


@pytest.mark.asyncio
async def test_list_media_skips_count_and_favorite_counts_when_include_total_false(fake_db, user):
    fake_db.execute = AsyncMock()
    service = MediaQueryService(fake_db)
    service._fetch_page_rows = AsyncMock(return_value=[])
    service._favorite_repo.get_favorited_ids = AsyncMock(return_value=set())
    service._favorite_repo.get_favorite_counts = AsyncMock()
    service._fetch_tag_names = AsyncMock(return_value={})

    page = await service.list_media(
        user=user,
        state=MediaListState.ACTIVE,
        tags=None,
        character_names=None,
        series_names=None,
        exclude_tags=None,
        mode=TagFilterMode.AND,
        character_mode=TagFilterMode.AND,
        series_mode=TagFilterMode.AND,
        nsfw=NsfwFilter.DEFAULT,
        sensitive=SensitiveFilter.DEFAULT,
        status_filter=None,
        metadata=MediaMetadataFilter(),
        favorited=None,
        include_total=False,
    )

    assert page.total is None
    fake_db.execute.assert_not_awaited()
    service._favorite_repo.get_favorite_counts.assert_not_awaited()
