from __future__ import annotations

import uuid

import pytest

from backend.app.errors.error import AppError
from backend.app.models.albums import Album, AlbumMedia
from backend.app.models.media import Media
from backend.app.models.media_interactions import UserFavorite
from backend.app.models.relations import MediaExternalRef
from backend.app.models.tags import MediaTag, Tag
from backend.app.schemas import (
    AlbumCreate,
    AlbumUpdate,
    MediaListState,
    MediaMetadataFilter,
    NsfwFilter,
    SensitiveFilter,
    SmartAlbumQuery,
    TagFilterMode,
)
from backend.app.services.albums import AlbumService
from backend.app.services.lookalikes import LookalikeService
from backend.app.services.media.query import MediaQueryService

BASE = "f0f0f0f0f0f0f0f0"


def _flip(hex_value: str, bits: int, start: int = 0) -> str:
    value = int(hex_value, 16)
    for bit in range(start, start + bits):
        value ^= 1 << bit
    return f"{value:016x}"


async def _browse(db_session, user) -> list[uuid.UUID]:
    page = await MediaQueryService(db_session).list_media(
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
        page_size=100,
    )
    return [item.id for item in page.items]


@pytest.mark.asyncio
async def test_groups_link_close_hashes_skip_trash_far_and_ignored(db_session, make_user, make_media):
    viewer = await make_user()
    a = await make_media(phash=BASE)
    b = await make_media(phash=_flip(BASE, 2))
    c = await make_media(phash=_flip(BASE, 4, start=60))  # 4 from a, 6 from b
    far = await make_media(phash="0f0f0f0f0f0f0f0f")
    await make_media(phash=BASE, deleted=True)
    await make_media(phash=None)
    b.width, b.height, b.file_size = 2000, 2000, 10
    await db_session.commit()

    service = LookalikeService(db_session)
    page = await service.list_groups(viewer)
    assert page.total_groups == 1
    assert page.pending_fingerprints == 1
    group = page.groups[0]
    assert {item.id for item in group.items} == {a.id, b.id, c.id}
    assert far.id not in {item.id for item in group.items}
    # Biggest picture is the suggested keeper and listed first.
    assert group.suggested_keep_id == b.id
    assert group.items[0].id == b.id
    assert group.same_dimensions is False

    # Tight distance only links a-b.
    tight = await service.list_groups(viewer, max_distance=2)
    assert {item.id for item in tight.groups[0].items} == {a.id, b.id}

    await service.ignore([a.id, b.id, c.id])
    assert (await service.list_groups(viewer)).total_groups == 0


@pytest.mark.asyncio
async def test_keep_moves_albums_sources_favorite_and_trashes_copies(db_session, make_user, make_media):
    viewer = await make_user()
    keep = await make_media(phash=BASE)
    copy = await make_media(phash=BASE)
    variant = await make_media(phash=BASE)
    album = Album(name="Fate")
    db_session.add(album)
    await db_session.flush()
    db_session.add_all(
        [
            AlbumMedia(album_id=album.id, media_id=copy.id, position=3),
            MediaExternalRef(media_id=copy.id, provider="twitter", external_id="1", url="https://x.com/a/status/1"),
            UserFavorite(media_id=copy.id),
        ]
    )
    variant.stack_id = copy.id
    await db_session.commit()

    result = await LookalikeService(db_session).keep(viewer, [keep.id], [copy.id])
    assert result.kept_id == keep.id
    assert result.trashed == 1
    assert (result.albums_merged, result.sources_merged, result.favorite_merged) == (1, 1, True)

    await db_session.refresh(copy)
    await db_session.refresh(variant)
    assert copy.deleted_at is not None
    assert variant.stack_id == keep.id
    members = (await db_session.execute(
        AlbumMedia.__table__.select().where(AlbumMedia.album_id == album.id)
    )).all()
    assert {row.media_id for row in members} == {keep.id, copy.id}

    with pytest.raises(AppError):
        await LookalikeService(db_session).keep(viewer, [keep.id], [copy.id])


@pytest.mark.asyncio
async def test_stacks_hide_variants_until_cover_is_trashed(db_session, make_user, make_media):
    viewer = await make_user()
    cover = await make_media()
    v1 = await make_media()
    v2 = await make_media()
    other = await make_media()
    await db_session.commit()

    service = LookalikeService(db_session)
    stack = await service.create_stack(viewer, cover.id, [cover.id, v1.id, v2.id])
    assert stack.cover_id == cover.id
    assert [item.id for item in stack.items][0] == cover.id
    assert {item.id for item in stack.items} == {cover.id, v1.id, v2.id}

    visible = await _browse(db_session, viewer)
    assert cover.id in visible and other.id in visible
    assert v1.id not in visible and v2.id not in visible
    page = await MediaQueryService(db_session).list_media(
        user=viewer, state=MediaListState.ACTIVE, tags=None, character_names=None,
        series_names=None, exclude_tags=None, mode=TagFilterMode.AND,
        character_mode=TagFilterMode.AND, series_mode=TagFilterMode.AND,
        nsfw=NsfwFilter.DEFAULT, sensitive=SensitiveFilter.DEFAULT, status_filter=None,
        metadata=MediaMetadataFilter(), favorited=None, page_size=100,
    )
    counts = {item.id: item.stack_count for item in page.items}
    assert counts[cover.id] == 2

    # Re-stacking under another cover merges the old stack into the new one.
    merged = await service.create_stack(viewer, other.id, [cover.id])
    assert {item.id for item in merged.items} == {other.id, cover.id, v1.id, v2.id}
    assert (await service.get_stack(viewer, v1.id)).cover_id == other.id

    # A variant can leave; a cover dissolves the whole stack.
    assert await service.unstack(viewer, v1.id) == 1
    assert await service.unstack(viewer, other.id) == 2
    assert set(await _browse(db_session, viewer)) >= {cover.id, v1.id, v2.id, other.id}

    await service.create_stack(viewer, cover.id, [v1.id])
    cover_row = await db_session.get(Media, cover.id)
    from datetime import datetime, timezone
    cover_row.deleted_at = datetime.now(timezone.utc)
    await db_session.commit()
    assert v1.id in await _browse(db_session, viewer)


@pytest.mark.asyncio
async def test_smart_album_follows_saved_search(db_session, make_user, make_media):
    viewer = await make_user()
    saber = await make_media()
    rin = await make_media()
    both = await make_media()
    tag_saber = Tag(name="saber_(fate)", category=4, media_count=2)
    tag_rin = Tag(name="tohsaka_rin", category=4, media_count=2)
    db_session.add_all([tag_saber, tag_rin])
    await db_session.flush()
    db_session.add_all(
        [
            MediaTag(media_id=saber.id, tag_id=tag_saber.id, confidence=0.9),
            MediaTag(media_id=both.id, tag_id=tag_saber.id, confidence=0.9),
            MediaTag(media_id=rin.id, tag_id=tag_rin.id, confidence=0.9),
            MediaTag(media_id=both.id, tag_id=tag_rin.id, confidence=0.9),
        ]
    )
    await db_session.commit()

    service = AlbumService(db_session)
    body = AlbumCreate(
        name="Saber",
        smart_query=SmartAlbumQuery.model_validate({"tag": "saber_(fate)", "sort_by": "uploaded_at", "unknown": 1}),
    )
    created = await service.create_album(viewer, body.name, body.description, body.is_nsfw, body.smart_query)
    assert created.smart_query == {"tag": ["saber_(fate)"], "sort_by": "uploaded_at"}
    assert created.media_count == 2
    assert {p.id for p in created.preview_media} == {saber.id, both.id}

    page = await service.list_album_media(created.id, viewer, None, None, TagFilterMode.AND, None, 50)
    assert {item.id for item in page.items} == {saber.id, both.id}
    narrowed = await service.list_album_media(created.id, viewer, ["tohsaka_rin"], None, TagFilterMode.AND, None, 50)
    assert [item.id for item in narrowed.items] == [both.id]

    # The gallery-style search with album_id (what the album page uses) follows it too.
    via_search = await MediaQueryService(db_session).list_media(
        user=viewer, state=MediaListState.ACTIVE, tags=None, character_names=None,
        series_names=None, exclude_tags=None, mode=TagFilterMode.AND,
        character_mode=TagFilterMode.AND, series_mode=TagFilterMode.AND,
        nsfw=NsfwFilter.DEFAULT, sensitive=SensitiveFilter.DEFAULT, status_filter=None,
        metadata=MediaMetadataFilter(), favorited=None, album_id=created.id, page_size=50,
    )
    assert {item.id for item in via_search.items} == {saber.id, both.id}
    timeline = await MediaQueryService(db_session).get_timeline(viewer, album_id=created.id)
    assert sum(bucket.count for bucket in timeline.buckets) == 2

    # New matches show up by themselves.
    late = await make_media()
    db_session.add(MediaTag(media_id=late.id, tag_id=tag_saber.id, confidence=0.9))
    await db_session.commit()
    page = await service.list_album_media(created.id, viewer, None, None, TagFilterMode.AND, None, 50)
    assert late.id in {item.id for item in page.items}

    with pytest.raises(AppError) as exc:
        await service.bulk_add_to_album(created.id, [rin.id], viewer)
    assert exc.value.status_code == 422

    album, rows = await service.get_album_download_media(created.id, viewer)
    assert {row.id for row in rows} == {saber.id, both.id, late.id}

    # Clearing the saved search turns it back into a normal (empty) album.
    album_row = await db_session.get(Album, created.id)
    updated = await service.update_album(
        created.id, AlbumUpdate(smart_query=None, version=album_row.version), viewer
    )
    assert updated.smart_query is None
    assert updated.media_count == 0
