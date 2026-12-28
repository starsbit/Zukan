from __future__ import annotations
import uuid
import pytest
from backend.app.models.albums import Album, AlbumMedia
from backend.app.repositories.albums import AlbumRepository


@pytest.mark.asyncio
async def test_album_reads_hide_nsfw_previews_cover_and_nsfw_albums(db_session, make_user, make_media):
    from backend.app.services.albums import AlbumService

    viewer = await make_user(show_nsfw=False)
    safe1 = await make_media()
    lewd = await make_media(is_nsfw=True)
    safe2 = await make_media()
    trashed = await make_media(deleted=True)
    flagged_album_item = await make_media()

    mixed = Album(name="mixed", cover_media_id=lewd.id)
    lewd_album = Album(name="lewd album", is_nsfw=True)
    db_session.add_all([mixed, lewd_album])
    await db_session.flush()
    db_session.add_all([
        AlbumMedia(album_id=mixed.id, media_id=lewd.id, position=0),
        AlbumMedia(album_id=mixed.id, media_id=trashed.id, position=1),
        AlbumMedia(album_id=mixed.id, media_id=safe1.id, position=2),
        AlbumMedia(album_id=mixed.id, media_id=flagged_album_item.id, position=3),
        AlbumMedia(album_id=mixed.id, media_id=safe2.id, position=4),
        AlbumMedia(album_id=lewd_album.id, media_id=flagged_album_item.id, position=0),
    ])
    await db_session.commit()

    service = AlbumService(db_session)
    hidden = await service.list_albums(viewer)
    by_name = {a.name: a for a in hidden.items}
    assert set(by_name) == {"mixed"}
    assert hidden.total == 1
    assert by_name["mixed"].cover_media_id is None
    assert [p.id for p in by_name["mixed"].preview_media] == [safe1.id, safe2.id]

    viewer.show_nsfw = True
    shown = await service.list_albums(viewer)
    by_name = {a.name: a for a in shown.items}
    assert set(by_name) == {"mixed", "lewd album"}
    assert by_name["lewd album"].is_nsfw is True
    assert by_name["mixed"].cover_media_id == lewd.id
    assert [p.id for p in by_name["mixed"].preview_media] == [lewd.id, safe1.id, flagged_album_item.id, safe2.id]


@pytest.mark.asyncio
async def test_build_download_metadata_collects_tags_entities_refs_albums(db_session, make_media):
    from backend.app.models.relations import MediaEntity, MediaEntityType, MediaExternalRef
    from backend.app.models.tags import MediaTag, Tag
    from backend.app.services.media.download_metadata import build_download_metadata

    tagged = await make_media()
    bare = await make_media()
    tag_hi = Tag(name="1girl", category=0, media_count=1)
    tag_lo = Tag(name="saber_(fate)", category=4, media_count=1)
    album = Album(name="Fate", is_nsfw=True)
    db_session.add_all([tag_hi, tag_lo, album])
    await db_session.flush()
    db_session.add_all([
        MediaTag(media_id=tagged.id, tag_id=tag_lo.id, confidence=0.5),
        MediaTag(media_id=tagged.id, tag_id=tag_hi.id, confidence=0.9),
        MediaEntity(media_id=tagged.id, entity_type=MediaEntityType.character, name="Saber", role="primary", source="manual"),
        MediaEntity(media_id=tagged.id, entity_type=MediaEntityType.series, name="Fate/stay night", role="primary", source="manual"),
        MediaExternalRef(media_id=tagged.id, provider="pixiv", external_id="123", url="https://example.com/123"),
        AlbumMedia(album_id=album.id, media_id=tagged.id, position=0),
    ])
    await db_session.flush()

    meta = await build_download_metadata(db_session, [tagged, bare])

    item = meta[tagged.id]
    assert item["tags"] == ["1girl", "saber_(fate)"]
    assert item["tag_details"][0]["confidence"] == 0.9
    assert item["characters"] == ["Saber"]
    assert item["series"] == ["Fate/stay night"]
    assert item["external_refs"] == [{"provider": "pixiv", "external_id": "123", "url": "https://example.com/123"}]
    assert item["albums"] == ["Fate"]
    assert item["is_nsfw"] is True
    assert meta[bare.id]["tags"] == [] and meta[bare.id]["is_nsfw"] is False


@pytest.mark.asyncio
async def test_album_counts_cover_and_total_ignore_what_is_not_shown(db_session, make_user, make_media):
    from backend.app.schemas import TagFilterMode
    from backend.app.services.albums import AlbumService

    viewer = await make_user(show_nsfw=False)
    cover = await make_media()
    trashed = await make_media(deleted=True)
    lewd = await make_media(is_nsfw=True)
    others = [await make_media() for _ in range(2)]
    album = Album(name="trip", cover_media_id=cover.id)
    db_session.add(album)
    await db_session.flush()
    for position, media in enumerate([trashed, cover, lewd, *others]):
        db_session.add(AlbumMedia(album_id=album.id, media_id=media.id, position=position))
    await db_session.commit()

    service = AlbumService(db_session)
    assert (await service.album_read(album, viewer)).media_count == 3
    first = await service.list_album_media(album.id, viewer, None, None, TagFilterMode.AND, None, 2)
    second = await service.list_album_media(
        album.id, viewer, None, None, TagFilterMode.AND, first.next_cursor, 2
    )
    assert (first.total, second.total) == (3, 3)
    assert (len(first.items), len(second.items)) == (2, 1)

    # The next cover is one that can be shown, not the trashed first item.
    await service.remove_media_from_album(album.id, cover.id, viewer)
    assert album.cover_media_id == lewd.id
