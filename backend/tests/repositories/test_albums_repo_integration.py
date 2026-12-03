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
