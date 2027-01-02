"""Editing, searching and trashing against a real database."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from backend.app.models.albums import Album
from backend.app.models.lookalikes import MediaLookalikeIgnore
from backend.app.models.relations import MediaEntity, OwnedEntity
from backend.app.models.tags import MediaTag, MediaTagSource, Tag
from backend.app.schemas import (
    MediaAnnotationBatchUpdate,
    MediaListState,
    MediaMetadataFilter,
    MediaUpdate,
    NsfwFilter,
    SensitiveFilter,
    TagFilterMode,
)
from backend.app.services.albums import AlbumService
from backend.app.services.lookalikes import LookalikeService
from backend.app.services.media.interactions import MediaInteractionService
from backend.app.services.media.lifecycle import MediaLifecycleService
from backend.app.services.media.metadata import MediaMetadataService
from backend.app.services.media.query import MediaQueryService
from backend.app.services.relations import RelationService
from backend.app.services.tags import TagService
from backend.app.repositories.tags import TagRepository
from backend.app.utils.tagging import TaggingResult, TagPrediction

pytestmark = pytest.mark.asyncio


def _metadata_service(db):
    query = MediaQueryService(db)
    return MediaMetadataService(db, query, MediaInteractionService(db, query))


async def _annotate(db, user, *media, **changes):
    await _metadata_service(db).bulk_update_annotations(
        MediaAnnotationBatchUpdate(media_ids=[m.id for m in media], **changes), user
    )


async def _autotag(db, media, *names):
    """Store tags the way the tagger does."""
    await TagService(db)._store_tagging_result(
        media,
        TaggingResult(
            predictions=[TagPrediction(name=n, category=0, confidence=0.9) for n in names],
            is_nsfw=False,
        ),
    )
    await db.commit()


async def _edit_tags(db, user, media, *names):
    return await _metadata_service(db).update_media_metadata(
        media.id, user, MediaUpdate(tags=list(names))
    )


async def _tags(db, media) -> dict[str, str]:
    rows = await db.execute(
        select(Tag.name, MediaTag.source)
        .join(MediaTag, MediaTag.tag_id == Tag.id)
        .where(MediaTag.media_id == media.id)
    )
    return {name: source.value for name, source in rows}


async def _search(db, user, **filters) -> set:
    arguments = {
        "state": MediaListState.ACTIVE,
        "tags": None,
        "character_names": None,
        "series_names": None,
        "exclude_tags": None,
        "mode": TagFilterMode.AND,
        "character_mode": TagFilterMode.AND,
        "series_mode": TagFilterMode.AND,
        "nsfw": NsfwFilter.DEFAULT,
        "sensitive": SensitiveFilter.DEFAULT,
        "status_filter": None,
        "metadata": MediaMetadataFilter(),
        "favorited": None,
        "page_size": 100,
        **filters,
    }
    page = await MediaQueryService(db).list_media(user=user, **arguments)
    assert page.total is None or page.total == len(page.items)
    return {item.id for item in page.items}


def _lifecycle(db):
    return MediaLifecycleService(db, MediaQueryService(db))


# ------------------------------------------------------------- manual tags


async def test_hand_edited_tags_survive_tagging_again(db_session, make_user, make_media):
    user, media = await make_user(), await make_media()
    await _autotag(db_session, media, "1girl", "solo")
    await _edit_tags(db_session, user, media, "1girl", "my_oc")
    assert await _tags(db_session, media) == {"1girl": "auto", "my_oc": "manual"}

    await _autotag(db_session, media, "smile")
    assert await _tags(db_session, media) == {"my_oc": "manual", "smile": "auto"}


async def test_tags_added_in_bulk_can_be_edited_removed_and_merged(db_session, make_user, make_media):
    user, edited, removed, merged = await make_user(), await make_media(), await make_media(), await make_media()
    await _annotate(db_session, user, edited, add_tags=["oops", "cat"])
    await _annotate(db_session, user, removed, add_tags=["wrong", "cat"])
    await _annotate(db_session, user, merged, add_tags=["kitty"])
    ids = {tag.name: tag.id for tag in (await db_session.execute(select(Tag))).scalars()}

    await _edit_tags(db_session, user, edited, "cat")
    assert await _tags(db_session, edited) == {"cat": "manual"}

    result = await TagService(db_session).remove_tag_from_media_by_id(user, tag_id=ids["wrong"])
    assert result.deleted_tag is True
    assert await _tags(db_session, removed) == {"cat": "manual"}

    result = await TagService(db_session).merge_tag_by_id(
        user, tag_id=ids["kitty"], target_tag_id=ids["cat"]
    )
    assert result.deleted_source is True
    assert await _tags(db_session, merged) == {"cat": "manual"}


async def test_merging_tags_keeps_who_set_them(db_session, make_user, make_media):
    user, auto, both = await make_user(), await make_media(), await make_media()
    await _autotag(db_session, auto, "kitty", "tree")
    await _autotag(db_session, both, "cat")
    await _annotate(db_session, user, both, add_tags=["kitty", "mine"])
    ids = {tag.name: tag.id for tag in (await db_session.execute(select(Tag))).scalars()}
    await TagService(db_session).merge_tag_by_id(user, tag_id=ids["kitty"], target_tag_id=ids["cat"])
    assert await _tags(db_session, auto) == {"cat": "auto", "tree": "auto"}
    assert await _tags(db_session, both) == {"cat": "manual", "mine": "manual"}


async def test_kept_manual_tag_still_counts_for_nsfw(db_session, make_user, make_media):
    user, media = await make_user(), await make_media()
    await _annotate(db_session, user, media, add_tags=["nsfw"])
    assert media.is_nsfw is True
    await _autotag(db_session, media, "1girl")
    assert set(await _tags(db_session, media)) == {"nsfw", "1girl"}
    assert media.is_nsfw is True


# ------------------------------------------------------------------- trash


async def test_trashed_media_keep_their_last_tag_and_character(db_session, make_user, make_media):
    user, trashed, active = await make_user(), await make_media(), await make_media()
    for media in (trashed, active):
        await _autotag(db_session, media, "rare", "common")
    await _annotate(db_session, user, trashed, active, add_character_names=["Saber"])
    await _lifecycle(db_session).soft_delete_media(trashed.id, user)

    await _edit_tags(db_session, user, active, "common")
    await _annotate(db_session, user, active, remove_character_names=["Saber"])
    listed = {tag.name for tag in (await TagService(db_session).list_tags(user, category=None)).items}
    assert listed == {"common"}

    await _lifecycle(db_session).restore_media(trashed.id, user)
    assert set(await _tags(db_session, trashed)) == {"rare", "common"}
    assert await _search(db_session, user, character_names=["saber"]) == {trashed.id}
    names = (await RelationService(db_session).list_character_names(user)).items
    assert [(item.name, item.media_count) for item in names] == [("Saber", 1)]


async def test_unused_tags_and_characters_are_still_deleted(db_session, make_user, make_media):
    user, media = await make_user(), await make_media()
    await _autotag(db_session, media, "rare", "common")
    await _annotate(db_session, user, media, add_character_names=["Saber"])
    await _edit_tags(db_session, user, media, "common")
    await _annotate(db_session, user, media, remove_character_names=["Saber"])
    assert list((await db_session.execute(select(Tag.name))).scalars()) == ["common"]
    assert list((await db_session.execute(select(OwnedEntity.name))).scalars()) == []


async def test_tags_of_trashed_media_can_be_edited(db_session, make_user, make_media):
    user, media = await make_user(), await make_media(deleted=True)
    detail = await _edit_tags(db_session, user, media, "keepme")
    assert detail.tags == ["keepme"]


# ------------------------------------------------------------------ search


@pytest.mark.parametrize("name", ["^_^", "初音ミク", "レム"])
async def test_filters_match_names_without_latin_letters(db_session, make_user, make_media, name):
    user, wanted, other = await make_user(), await make_media(), await make_media()
    await _annotate(
        db_session, user, wanted,
        add_tags=[name], add_character_names=[name], add_series_names=[name],
    )
    await _annotate(
        db_session, user, other,
        add_tags=["セイバー"], add_character_names=["セイバー"], add_series_names=["Fate"],
    )
    for mode in TagFilterMode:
        assert await _search(db_session, user, tags=[name], mode=mode) == {wanted.id}
        assert await _search(db_session, user, character_names=[name], character_mode=mode) == {wanted.id}
        assert await _search(db_session, user, series_names=[name], series_mode=mode) == {wanted.id}
    assert await _search(db_session, user, exclude_tags=[name]) == {other.id}
    assert await _search(db_session, user, tags=["存在しない"]) == set()
    assert await _search(db_session, user, character_names=["存在しない"]) == set()
    assert await _search(db_session, user, tags=["  "], character_names=[" "]) == {wanted.id, other.id}


async def test_favorited_filter_works_both_ways(db_session, make_user, make_media):
    user, liked, other = await make_user(), await make_media(), await make_media()
    await db_session.commit()
    await MediaInteractionService(db_session, MediaQueryService(db_session)).favorite_media(liked.id, user)
    assert await _search(db_session, user, favorited=True) == {liked.id}
    assert await _search(db_session, user, favorited=False) == {other.id}
    assert await _search(db_session, user) == {liked.id, other.id}


async def test_unknown_status_matches_nothing(db_session, make_user, make_media):
    user, media = await make_user(), await make_media()
    await db_session.commit()
    status = media.tagging_status.value
    assert await _search(db_session, user, status_filter="bogus") == set()
    assert await _search(db_session, user, status_filter=f"bogus,{status}") == {media.id}
    assert await _search(db_session, user, status_filter="any") == {media.id}


@pytest.mark.parametrize(
    "saved",
    [
        {"captured_month": 2, "captured_day": 30},
        {"captured_year": 2023, "captured_month": 2, "captured_day": 29},
        {"captured_after": "2026-02-01T00:00:00Z", "captured_before": "2026-01-01T00:00:00Z"},
        {"uploaded_year": 99999},
        {"status": "bogus"},
    ],
)
async def test_albums_stay_listable_with_a_broken_saved_search(db_session, make_user, make_media, saved):
    user = await make_user()
    await make_media()
    broken = Album(name="broken", smart_query=saved)
    db_session.add_all([broken, Album(name="normal")])
    await db_session.commit()
    service = AlbumService(db_session)
    albums = {album.name: album.media_count for album in (await service.list_albums(user)).items}
    assert albums == {"broken": 0, "normal": 0}
    page = await service.list_album_media(broken.id, user, None, None, TagFilterMode.AND, None, 50)
    assert page.items == []


# ------------------------------------------------------- characters, stacks


async def test_character_can_be_renamed_to_another_spelling(db_session, make_user, make_media):
    user, media = await make_user(), await make_media()
    await _annotate(db_session, user, media, add_character_names=["saber_(fate)"])
    result = await RelationService(db_session).rename_character_name(
        user, character_name="saber_(fate)", new_name="Saber (Fate)"
    )
    assert (result.matched_media, result.updated_media, result.deleted_source) == (1, 1, False)
    assert list((await db_session.execute(select(MediaEntity.name))).scalars()) == ["Saber (Fate)"]
    assert list((await db_session.execute(select(OwnedEntity.name))).scalars()) == ["Saber (Fate)"]


async def test_large_group_can_be_marked_as_different(db_session, make_user, make_media):
    await make_user()
    media = [await make_media() for _ in range(200)]
    await db_session.commit()
    service = LookalikeService(db_session)
    assert await service.ignore([m.id for m in media]) == 19900
    assert await service.ignore([m.id for m in media[:3]]) == 3
    stored = await db_session.scalar(select(func.count()).select_from(MediaLookalikeIgnore))
    assert stored == 19900


async def test_stack_leaves_out_a_trashed_cover(db_session, make_user, make_media):
    user, cover, first, second = await make_user(), await make_media(), await make_media(), await make_media()
    await db_session.commit()
    service = LookalikeService(db_session)
    await service.create_stack(user, cover.id, [first.id, second.id])
    await _lifecycle(db_session).soft_delete_media(cover.id, user)
    assert {i.id for i in (await service.get_stack(user, first.id)).items} == {first.id, second.id}
    await _lifecycle(db_session).restore_media(cover.id, user)
    assert [i.id for i in (await service.get_stack(user, first.id)).items][0] == cover.id


async def test_uploaded_tags_are_manual(db_session, make_user, make_media):
    from types import SimpleNamespace

    from backend.app.services.media.upload import MediaUploadWorkflow

    media = await make_media()
    workflow = MediaUploadWorkflow(
        db=db_session, query=SimpleNamespace(), tags_repo=TagRepository(db_session), post_processor=SimpleNamespace()
    )
    await workflow._apply_manual_annotations(media=media, normalized_tags=["my_oc"])
    await _autotag(db_session, media, "1girl")
    assert await _tags(db_session, media) == {"my_oc": MediaTagSource.manual.value, "1girl": "auto"}
