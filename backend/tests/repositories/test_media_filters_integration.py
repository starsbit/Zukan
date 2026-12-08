from __future__ import annotations
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select, text
from backend.app.models.media import Media
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.models.tags import MediaTag, Tag
from backend.app.repositories import media_filters
from backend.app.schemas import MediaMetadataFilter, NsfwFilter, SensitiveFilter, TagFilterMode

def test_media_date_part_filters_use_range_predicates_when_year_is_present():
    captured_stmt = media_filters.apply_captured_at_filters(
        select(Media),
        MediaMetadataFilter(captured_year=2026, captured_month=3, captured_day=29),
    )
    uploaded_stmt = media_filters.apply_uploaded_at_filters(
        select(Media),
        MediaMetadataFilter(uploaded_year=2026, uploaded_month=3),
    )

    captured_sql = str(captured_stmt).upper()
    uploaded_sql = str(uploaded_stmt).upper()
    assert "EXTRACT(YEAR" not in captured_sql
    assert "EXTRACT(MONTH" not in captured_sql
    assert "EXTRACT(DAY" not in captured_sql
    assert "COALESCE(MEDIA.CAPTURED_AT, MEDIA.UPLOADED_AT) >=" in captured_sql
    assert "COALESCE(MEDIA.CAPTURED_AT, MEDIA.UPLOADED_AT) <" in captured_sql
    assert "EXTRACT(YEAR" not in uploaded_sql
    assert "EXTRACT(MONTH" not in uploaded_sql
    assert "MEDIA.UPLOADED_AT >=" in uploaded_sql
    assert "MEDIA.UPLOADED_AT <" in uploaded_sql

@pytest.mark.asyncio
async def test_media_filters_tag_character_ocr_and_nsfw(db_session, make_user, make_media):
    user = await make_user()
    m1 = await make_media(is_nsfw=False)
    m2 = await make_media(is_nsfw=True)
    t_safe = Tag(name='safe', category=0, media_count=1)
    t_nsfw = Tag(name='nsfw', category=9, media_count=1)
    db_session.add_all([t_safe, t_nsfw])
    await db_session.flush()
    db_session.add_all([MediaTag(media_id=m1.id, tag_id=t_safe.id, confidence=0.9), MediaTag(media_id=m2.id, tag_id=t_nsfw.id, confidence=0.9), MediaEntity(media_id=m1.id, entity_type=MediaEntityType.character, name='Saber Alter', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=m1.id, entity_type=MediaEntityType.series, name='Fate Stay Night', role='primary', source='manual', confidence=0.9)])
    m1.ocr_text = 'fate stay'
    await db_session.flush()
    stmt = select(type(m1))
    stmt = media_filters.apply_tag_filters(stmt, ['safe'], None, TagFilterMode.AND)
    rows = (await db_session.execute(stmt)).scalars().all()
    assert {r.id for r in rows} == {m1.id}
    stmt2 = select(type(m1))
    stmt2 = media_filters.apply_tag_filters(stmt2, None, ['nsfw'], TagFilterMode.OR)
    rows2 = (await db_session.execute(stmt2)).scalars().all()
    assert {r.id for r in rows2} == {m1.id}
    stmt3 = media_filters.apply_character_name_filter(select(type(m1)), ['saber alter'])
    rows3 = (await db_session.execute(stmt3)).scalars().all()
    assert {r.id for r in rows3} == {m1.id}
    stmt_series = media_filters.apply_series_name_filter(select(type(m1)), ['fate stay night'])
    rows_series = (await db_session.execute(stmt_series)).scalars().all()
    assert {r.id for r in rows_series} == {m1.id}
    stmt4 = media_filters.apply_ocr_text_filter(select(type(m1)), 'fate')
    rows4 = (await db_session.execute(stmt4)).scalars().all()
    assert {r.id for r in rows4} == {m1.id}
    stmt5 = media_filters.apply_nsfw_list_filter(select(type(m1)), user, NsfwFilter.DEFAULT)
    rows5 = (await db_session.execute(stmt5)).scalars().all()
    assert {r.id for r in rows5} == {m1.id}

@pytest.mark.asyncio
async def test_media_filters_match_display_form_tag_names(db_session, make_user, make_media):
    await make_user()
    full_body = await make_media()
    upper_body = await make_media()
    full_body_tag = Tag(name='full_body', category=0, media_count=1)
    upper_body_tag = Tag(name='upper_body', category=0, media_count=1)
    db_session.add_all([full_body_tag, upper_body_tag])
    await db_session.flush()
    db_session.add_all([MediaTag(media_id=full_body.id, tag_id=full_body_tag.id, confidence=0.9), MediaTag(media_id=upper_body.id, tag_id=upper_body_tag.id, confidence=0.9)])
    await db_session.flush()
    rows = (await db_session.execute(media_filters.apply_tag_filters(select(type(full_body)), ['Full Body'], None, TagFilterMode.AND))).scalars().all()
    excluded_rows = (await db_session.execute(media_filters.apply_tag_filters(select(type(full_body)), None, ['Full Body'], TagFilterMode.AND))).scalars().all()
    assert {row.id for row in rows} == {full_body.id}
    assert {row.id for row in excluded_rows} == {upper_body.id}

@pytest.mark.asyncio
async def test_media_filters_use_effective_classification_overrides(db_session, make_user, make_media):
    user = await make_user(show_nsfw=False, show_sensitive=False)
    auto_safe = await make_media(is_nsfw=False, is_sensitive=False)
    manual_nsfw = await make_media(is_nsfw=False, is_sensitive=False, is_nsfw_override=True)
    manual_safe = await make_media(is_nsfw=True, is_sensitive=True, is_nsfw_override=False, is_sensitive_override=False)
    manual_sensitive = await make_media(is_nsfw=False, is_sensitive=False, is_sensitive_override=True)
    await db_session.flush()
    default_nsfw_rows = (await db_session.execute(media_filters.apply_nsfw_list_filter(select(type(auto_safe)), user, NsfwFilter.DEFAULT))).scalars().all()
    assert {row.id for row in default_nsfw_rows} == {auto_safe.id, manual_safe.id, manual_sensitive.id}
    only_nsfw_rows = (await db_session.execute(media_filters.apply_nsfw_list_filter(select(type(auto_safe)), user, NsfwFilter.ONLY))).scalars().all()
    assert {row.id for row in only_nsfw_rows} == {manual_nsfw.id}
    default_sensitive_rows = (await db_session.execute(media_filters.apply_sensitive_list_filter(select(type(auto_safe)), user, SensitiveFilter.DEFAULT))).scalars().all()
    assert {row.id for row in default_sensitive_rows} == {auto_safe.id, manual_nsfw.id, manual_safe.id}
    only_sensitive_rows = (await db_session.execute(media_filters.apply_sensitive_list_filter(select(type(auto_safe)), user, SensitiveFilter.ONLY))).scalars().all()
    assert {row.id for row in only_sensitive_rows} == {manual_sensitive.id}

@pytest.mark.asyncio
async def test_media_filters_media_type_and_captured_at(db_session, make_user, make_media):
    await make_user()
    m1 = await make_media()
    m2 = await make_media()
    m1.captured_at = datetime.now(timezone.utc) - timedelta(days=365)
    m2.captured_at = datetime.now(timezone.utc)
    await db_session.flush()
    stmt = media_filters.apply_media_type_filters(select(type(m1)), ['image'])
    rows = (await db_session.execute(stmt)).scalars().all()
    assert len(rows) >= 2
    metadata = MediaMetadataFilter(captured_before=datetime.now(timezone.utc) - timedelta(days=100))
    stmt2 = media_filters.apply_captured_at_filters(select(type(m1)), metadata)
    rows2 = (await db_session.execute(stmt2)).scalars().all()
    assert {r.id for r in rows2} == {m1.id}

@pytest.mark.asyncio
async def test_media_filters_support_uploaded_at_constraints(db_session, make_user, make_media):
    await make_user()
    march_match = await make_media()
    future_media = await make_media()
    march_match.uploaded_at = datetime(2026, 3, 29, 12, 0, tzinfo=timezone.utc)
    future_media.uploaded_at = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    await db_session.flush()
    metadata = MediaMetadataFilter(uploaded_year=2026, uploaded_month=3, uploaded_day=29, uploaded_before_year=2027)
    stmt = media_filters.apply_uploaded_at_filters(select(type(march_match)), metadata)
    rows = (await db_session.execute(stmt)).scalars().all()
    assert {row.id for row in rows} == {march_match.id}

@pytest.mark.asyncio
async def test_media_filters_ocr_override_precedence_and_trgm_fuzzy_match(db_session, make_media):
    overridden = await make_media()
    overridden.ocr_text = "old stale dialog"
    overridden.ocr_text_override = "corrected chaldea quote"

    empty_override = await make_media()
    empty_override.ocr_text = "welcome to chaldea"
    empty_override.ocr_text_override = ""

    short_text = await make_media()
    short_text.ocr_text = "abc"
    await db_session.flush()

    matched_override = (
        await db_session.execute(media_filters.apply_ocr_text_filter(select(Media), "corrected"))
    ).scalars().all()
    assert {row.id for row in matched_override} == {overridden.id}

    stale_rows = (
        await db_session.execute(media_filters.apply_ocr_text_filter(select(Media), "stale"))
    ).scalars().all()
    assert stale_rows == []

    fuzzy_rows = (
        await db_session.execute(media_filters.apply_ocr_text_filter(select(Media), "chaldia"))
    ).scalars().all()
    assert {row.id for row in fuzzy_rows} == {overridden.id, empty_override.id}

    short_exact = (
        await db_session.execute(media_filters.apply_ocr_text_filter(select(Media), "abc"))
    ).scalars().all()
    assert {row.id for row in short_exact} == {short_text.id}

    short_typo = (
        await db_session.execute(media_filters.apply_ocr_text_filter(select(Media), "abd"))
    ).scalars().all()
    assert short_typo == []


@pytest.mark.asyncio
async def test_media_filters_explain_uses_search_indexes(db_session, make_media):
    media = await make_media()
    media.ocr_text = "welcome to chaldea"
    tag = Tag(name="white_shirt", category=0, media_count=1)
    db_session.add(tag)
    await db_session.flush()
    db_session.add_all([
        MediaTag(media_id=media.id, tag_id=tag.id, confidence=0.9),
        MediaEntity(
            media_id=media.id,
            entity_type=MediaEntityType.character,
            name="Saber Alter",
            role="primary",
            source="manual",
            confidence=0.9,
        ),
    ])
    await db_session.flush()
    await db_session.execute(
        text(
            """
            INSERT INTO media (
                id, filename, original_filename, filepath, file_size, sha256,
                mime_type, media_type, is_nsfw, is_sensitive, ocr_text, file_status,
                tagging_status, thumbnail_status, poster_status, captured_at, version
            )
            SELECT
                gen_random_uuid(),
                'filler_' || gs || '.png',
                'filler_' || gs || '.png',
                '/tmp/filler_' || gs || '.png',
                1,
                md5('filler_explain_' || gs::text),
                'image/png',
                tpl.media_type,
                false,
                false,
                'filler dialogue line ' || gs || ' ' || repeat('y', 60),
                tpl.file_status,
                tpl.tagging_status,
                tpl.thumbnail_status,
                tpl.poster_status,
                tpl.captured_at,
                1
            FROM generate_series(1, 500) AS gs
            CROSS JOIN (
                SELECT media_type, file_status, tagging_status, thumbnail_status, poster_status, captured_at
                FROM media
                WHERE id = :media_id
            ) AS tpl
            """
        ),
        {"media_id": media.id},
    )
    await db_session.execute(
        text(
            """
            INSERT INTO tags (name, category, media_count)
            SELECT 'filler_tag_' || gs, 0, 1
            FROM generate_series(1, 500) AS gs
            """
        )
    )
    await db_session.execute(
        text(
            """
            INSERT INTO media_entities (id, media_id, entity_type, name, role, source, confidence)
            SELECT
                gen_random_uuid(),
                m.id,
                'character',
                'Filler Character ' || gs || ' ' || repeat('x', 80),
                'primary',
                'manual',
                0.9
            FROM generate_series(1, 3) AS gs
            CROSS JOIN media AS m
            WHERE m.id <> :media_id
            """
        ),
        {"media_id": media.id},
    )
    await db_session.execute(text("SELECT gin_clean_pending_list('ix_media_entities_normalized_name_trgm')"))
    await db_session.execute(text("SELECT gin_clean_pending_list('ix_media_ocr_searchable_trgm')"))
    await db_session.execute(text("ANALYZE media"))
    await db_session.execute(text("ANALYZE tags"))
    await db_session.execute(text("ANALYZE media_entities"))

    async def explain(stmt) -> str:
        await db_session.execute(text("SET LOCAL enable_seqscan = off"))
        sql = str(
            stmt.compile(
                dialect=db_session.bind.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )
        rows = (await db_session.execute(text(f"EXPLAIN {sql}"))).scalars().all()
        return "\n".join(rows)

    tag_plan = await explain(
        media_filters.apply_tag_filters(select(Media), ["white shirt"], None, TagFilterMode.AND)
    )
    assert (
        "ix_tags_normalized_name" in tag_plan
        or "ix_tags_normalized_name_trgm" in tag_plan
    ), tag_plan

    char_plan = await explain(
        media_filters.apply_character_name_filter(select(Media), ["Saber Alter"])
    )
    assert (
        "ix_media_entities_type_normalized_name_media_id" in char_plan
        or "ix_media_entities_normalized_name_trgm" in char_plan
    ), char_plan

    ocr_plan = await explain(
        media_filters.apply_ocr_text_filter(select(Media), "chaldea")
    )
    assert "ix_media_ocr_searchable_trgm" in ocr_plan, ocr_plan

@pytest.mark.asyncio
async def test_media_filters_support_entity_and_or_modes(db_session, make_user, make_media):
    await make_user()
    matching_both = await make_media()
    matching_one = await make_media()
    series_match = await make_media()
    db_session.add_all([MediaEntity(media_id=matching_both.id, entity_type=MediaEntityType.character, name='Rin Tohsaka', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=matching_both.id, entity_type=MediaEntityType.character, name='Saber Alter', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=matching_both.id, entity_type=MediaEntityType.series, name='Fate Stay Night', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=matching_both.id, entity_type=MediaEntityType.series, name='Tsukihime', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=matching_one.id, entity_type=MediaEntityType.character, name='Rin Tohsaka', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=matching_one.id, entity_type=MediaEntityType.series, name='Fate Stay Night', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=series_match.id, entity_type=MediaEntityType.character, name='Arcueid Brunestud', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=series_match.id, entity_type=MediaEntityType.series, name='Tsukihime', role='primary', source='manual', confidence=0.9)])
    await db_session.flush()
    character_and_stmt = media_filters.apply_character_name_filter(select(type(matching_both)), ['rin tohsaka', 'saber alter'], TagFilterMode.AND)
    character_and_rows = (await db_session.execute(character_and_stmt)).scalars().all()
    assert {row.id for row in character_and_rows} == {matching_both.id}
    character_or_stmt = media_filters.apply_character_name_filter(select(type(matching_both)), ['rin tohsaka', 'saber alter'], TagFilterMode.OR)
    character_or_rows = (await db_session.execute(character_or_stmt)).scalars().all()
    assert {row.id for row in character_or_rows} == {matching_both.id, matching_one.id}
    series_or_stmt = media_filters.apply_series_name_filter(select(type(matching_both)), ['fate stay night', 'tsukihime'], TagFilterMode.OR)
    series_or_rows = (await db_session.execute(series_or_stmt)).scalars().all()
    assert {row.id for row in series_or_rows} == {matching_both.id, matching_one.id, series_match.id}

@pytest.mark.asyncio
async def test_media_filters_match_apostrophe_entity_names(db_session, make_user, make_media):
    await make_user()
    match = await make_media()
    other = await make_media()
    db_session.add_all([MediaEntity(media_id=match.id, entity_type=MediaEntityType.character, name="jeanne_d'arc_(fate)", role='primary', source='manual', confidence=0.9), MediaEntity(media_id=other.id, entity_type=MediaEntityType.character, name='jeanne_alter_(fate)', role='primary', source='manual', confidence=0.9)])
    await db_session.flush()
    stmt = media_filters.apply_character_name_filter(select(type(match)), ["Jeanne D'Arc (Fate)"])
    rows = (await db_session.execute(stmt)).scalars().all()
    assert {row.id for row in rows} == {match.id}

@pytest.mark.asyncio
async def test_media_filters_match_character_name_on_token_boundaries(db_session, make_user, make_media):
    await make_user()
    aru = await make_media()
    koharu = await make_media()
    db_session.add_all([MediaEntity(media_id=aru.id, entity_type=MediaEntityType.character, name='Aru (Blue Archive)', role='primary', source='manual', confidence=0.9), MediaEntity(media_id=koharu.id, entity_type=MediaEntityType.character, name='Koharu (Blue Archive)', role='primary', source='manual', confidence=0.9)])
    await db_session.flush()
    rows = (await db_session.execute(media_filters.apply_character_name_filter(select(type(aru)), ['Aru (Blue Archive)']))).scalars().all()
    assert {row.id for row in rows} == {aru.id}

@pytest.mark.asyncio
async def test_media_filters_support_combined_captured_at_constraints(db_session, make_user, make_media):
    await make_user()
    march_match = await make_media()
    future_media = await make_media()
    march_match.captured_at = datetime(2026, 3, 29, 12, 0, tzinfo=timezone.utc)
    future_media.captured_at = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    await db_session.flush()
    metadata = MediaMetadataFilter(captured_year=2026, captured_month=3, captured_day=29, captured_before_year=2027)
    stmt = media_filters.apply_captured_at_filters(select(type(march_match)), metadata)
    rows = (await db_session.execute(stmt)).scalars().all()
    assert {row.id for row in rows} == {march_match.id}


@pytest.mark.asyncio
async def test_media_in_nsfw_album_counts_as_nsfw(db_session, make_user, make_media):
    from backend.app.models.albums import Album, AlbumMedia

    user = await make_user(show_nsfw=False)
    plain = await make_media()
    in_nsfw_album = await make_media()
    in_safe_album = await make_media()
    nsfw_album = Album(name="lewd", is_nsfw=True)
    safe_album = Album(name="safe")
    db_session.add_all([nsfw_album, safe_album])
    await db_session.flush()
    db_session.add_all([
        AlbumMedia(album_id=nsfw_album.id, media_id=in_nsfw_album.id, position=0),
        AlbumMedia(album_id=safe_album.id, media_id=in_safe_album.id, position=0),
    ])
    await db_session.flush()
    ids = {plain.id, in_nsfw_album.id, in_safe_album.id}

    hidden = media_filters.apply_nsfw_list_filter(select(Media).where(Media.id.in_(ids)), user, NsfwFilter.DEFAULT)
    assert {m.id for m in (await db_session.execute(hidden)).scalars().all()} == {plain.id, in_safe_album.id}

    only = media_filters.apply_nsfw_list_filter(select(Media).where(Media.id.in_(ids)), user, NsfwFilter.ONLY)
    assert {m.id for m in (await db_session.execute(only)).scalars().all()} == {in_nsfw_album.id}
