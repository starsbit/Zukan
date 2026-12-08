from __future__ import annotations
import uuid
import pytest
from sqlalchemy import text
from backend.app.database.vector import _vector_literal
from backend.app.models.media import TaggingStatus
from backend.app.repositories.embeddings import (
    ACCESSIBLE_NEIGHBOR_PAGE_SQL,
    TWO_STAGE_ACCESSIBLE_NEIGHBOR_PAGE_SQL,
    MediaEmbeddingRepository,
)

def _vector(*values: float) -> list[float]:
    padded = list(values) + [0.0] * (512 - len(values))
    return padded[:512]

@pytest.mark.asyncio
async def test_embedding_repository_upsert_updates_existing_rows(db_session, make_user, make_media):
    await make_user(username='embedder', email='embedder@example.com')
    media = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    await repo.upsert(media_id=media.id, embedding=_vector(1.0, 0.0), model_version='test_v1')
    await db_session.flush()
    created = await repo.get_by_media_id(media.id)
    assert created is not None
    assert created.model_version == 'test_v1'
    await repo.upsert(media_id=media.id, embedding=_vector(0.0, 1.0), model_version='test_v2')
    await db_session.flush()
    await db_session.refresh(created)
    assert created.model_version == 'test_v2'
    assert created.embedding[:2] == pytest.approx([0.0, 1.0])

@pytest.mark.asyncio
async def test_embedding_repository_bulk_nearest_neighbors_scopes_and_excludes_targets(db_session, make_user, make_media):
    await make_user(username='bulk-owner', email='bulk-owner@example.com')
    target_one = await make_media(tagging_status=TaggingStatus.DONE)
    target_two = await make_media(tagging_status=TaggingStatus.DONE)
    neighbor_one = await make_media(tagging_status=TaggingStatus.DONE)
    neighbor_two = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    await repo.upsert(media_id=target_one.id, embedding=_vector(1.0, 0.0, 0.0), model_version='test_v1')
    await repo.upsert(media_id=target_two.id, embedding=_vector(0.0, 1.0, 0.0), model_version='test_v1')
    await repo.upsert(media_id=neighbor_one.id, embedding=_vector(0.99, 0.01, 0.0), model_version='test_v1')
    await repo.upsert(media_id=neighbor_two.id, embedding=_vector(0.01, 0.99, 0.0), model_version='test_v1')
    await db_session.flush()
    neighbors = await repo.nearest_neighbors_for_media_ids(media_ids=[target_one.id, target_two.id], limit=1, model_version='test_v1', exclude_media_ids=[target_one.id, target_two.id])
    assert [neighbor.media_id for neighbor in neighbors[target_one.id]] == [neighbor_one.id]
    assert [neighbor.media_id for neighbor in neighbors[target_two.id]] == [neighbor_two.id]

@pytest.mark.asyncio
async def test_embedding_repository_accessible_neighbors_respects_classification_settings(db_session, make_user, make_media):
    viewer = await make_user(username='safe-viewer', email='safe-viewer@example.com')
    target = await make_media(tagging_status=TaggingStatus.DONE)
    safe_match = await make_media(tagging_status=TaggingStatus.DONE)
    nsfw_match = await make_media(tagging_status=TaggingStatus.DONE, is_nsfw=True)
    sensitive_match = await make_media(tagging_status=TaggingStatus.DONE, is_sensitive=True)
    repo = MediaEmbeddingRepository(db_session)
    for media, vector in [(target, _vector(1.0, 0.0, 0.0)), (nsfw_match, _vector(0.99, 0.01, 0.0)), (sensitive_match, _vector(0.98, 0.02, 0.0)), (safe_match, _vector(0.9, 0.1, 0.0))]:
        await repo.upsert(media_id=media.id, embedding=vector, model_version='test_v1')
    await db_session.flush()
    hidden_neighbors = await repo.nearest_accessible_neighbors(media_id=target.id, user=viewer, limit=8, model_version='test_v1')
    assert [neighbor.media_id for neighbor in hidden_neighbors] == [safe_match.id]
    viewer.show_nsfw = True
    viewer.show_sensitive = True
    visible_neighbors = await repo.nearest_accessible_neighbors(media_id=target.id, user=viewer, limit=8, model_version='test_v1')
    assert [neighbor.media_id for neighbor in visible_neighbors] == [nsfw_match.id, sensitive_match.id, safe_match.id]
    viewer.is_admin = True
    viewer.show_nsfw = False
    viewer.show_sensitive = False
    admin_hidden_neighbors = await repo.nearest_accessible_neighbors(media_id=target.id, user=viewer, limit=8, model_version='test_v1')
    assert [neighbor.media_id for neighbor in admin_hidden_neighbors] == [safe_match.id]

@pytest.mark.asyncio
async def test_embedding_repository_accessible_neighbors_returns_empty_without_target_embedding(db_session, make_user, make_media):
    viewer = await make_user(username='missing-target', email='missing-target@example.com')
    target = await make_media(tagging_status=TaggingStatus.DONE)
    other = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    await repo.upsert(media_id=other.id, embedding=_vector(1.0, 0.0, 0.0), model_version='test_v1')
    await db_session.flush()
    neighbors = await repo.nearest_accessible_neighbors(media_id=target.id, user=viewer, limit=8, model_version='test_v1')
    assert neighbors == []

@pytest.mark.asyncio
async def test_embedding_repository_neighbor_page_walks_without_gaps(db_session, make_user, make_media):
    viewer = await make_user(username='pager', email='pager@example.com')
    target = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    await repo.upsert(media_id=target.id, embedding=_vector(1.0, 0.0), model_version='test_v1')
    matches = []
    for index in range(5):
        media = await make_media(tagging_status=TaggingStatus.DONE)
        same_distance = index in (1, 2)
        await repo.upsert(media_id=media.id, embedding=_vector(1.0, 0.1 if same_distance else 0.1 * (index + 1)), model_version='test_v1')
        matches.append(media.id)
    await db_session.flush()

    async def walk() -> list[uuid.UUID]:
        seen: list[uuid.UUID] = []
        after = None
        while True:
            page = await repo.accessible_neighbor_page(media_id=target.id, user=viewer, limit=2, model_version='test_v1', after=after)
            if not page:
                return seen
            seen.extend(neighbor.media_id for neighbor in page)
            after = (page[-1].distance, page[-1].media_id)

    everything = await walk()
    assert sorted(everything) == sorted(matches)
    assert len(set(everything)) == len(matches)


@pytest.mark.asyncio
async def test_embedding_repository_explain_stage1_uses_hnsw_index(
    db_session, make_user, make_media
):
    await make_user(username="hnsw-viewer", email="hnsw-viewer@example.com")
    target = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    target_vec = _vector(1.0, 0.0, 0.0)
    await repo.upsert(media_id=target.id, embedding=target_vec, model_version="test_v1")
    for idx in range(20):
        candidate = await make_media(tagging_status=TaggingStatus.DONE)
        await repo.upsert(
            media_id=candidate.id,
            embedding=_vector(1.0, 0.05 * (idx + 1), 0.0),
            model_version="test_v1",
        )
    await db_session.flush()

    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    await db_session.execute(text("SET LOCAL hnsw.ef_search = 128"))
    plan_rows = (
        await db_session.execute(
            text(f"EXPLAIN {TWO_STAGE_ACCESSIBLE_NEIGHBOR_PAGE_SQL}"),
            {
                "target_embedding": _vector_literal(target_vec),
                "candidate_k": 128,
                "media_id": target.id,
                "model_version": "test_v1",
                "max_distance": None,
                "show_nsfw": False,
                "show_sensitive": False,
                "after_distance": None,
                "after_id": None,
                "limit": 8,
            },
        )
    ).scalars().all()
    plan_text = "\n".join(plan_rows)
    assert "ix_media_embeddings_embedding_cosine" in plan_text, plan_text


@pytest.mark.asyncio
async def test_embedding_repository_min_similarity_filters_results(
    db_session, make_user, make_media
):
    viewer = await make_user(username="minsim-viewer", email="minsim-viewer@example.com")
    target = await make_media(tagging_status=TaggingStatus.DONE)
    close_match = await make_media(tagging_status=TaggingStatus.DONE)
    mid_match = await make_media(tagging_status=TaggingStatus.DONE)
    far_match = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    await repo.upsert(media_id=target.id, embedding=_vector(1.0, 0.0), model_version="test_v1")
    await repo.upsert(media_id=close_match.id, embedding=_vector(0.99, 0.01), model_version="test_v1")
    await repo.upsert(media_id=mid_match.id, embedding=_vector(0.8, 0.6), model_version="test_v1")
    await repo.upsert(media_id=far_match.id, embedding=_vector(0.0, 1.0), model_version="test_v1")
    await db_session.flush()

    filtered = await repo.accessible_neighbor_page(
        media_id=target.id,
        user=viewer,
        limit=10,
        model_version="test_v1",
        min_similarity=0.75,
    )
    assert [row.media_id for row in filtered] == [close_match.id, mid_match.id]
    assert all(row.similarity >= 0.75 for row in filtered)


@pytest.mark.asyncio
async def test_embedding_repository_two_stage_and_fallback_parity_with_ties_and_filtering(
    db_session, make_user, make_media
):
    viewer = await make_user(
        username="parity-viewer",
        email="parity-viewer@example.com",
        show_nsfw=False,
        show_sensitive=False,
    )
    target = await make_media(tagging_status=TaggingStatus.DONE)
    repo = MediaEmbeddingRepository(db_session)
    target_vec = _vector(1.0, 0.0, 0.0)
    await repo.upsert(media_id=target.id, embedding=target_vec, model_version="test_v1")

    # Insert 2100 closer NSFW/deleted rows so 128/512/2048 candidate stages are all
    # saturated and the repository falls back to ACCESSIBLE_NEIGHBOR_PAGE_SQL, plus
    # accessible tied matches past rank 2048.
    closer_vec = _vector_literal(_vector(1.0, 0.01, 0.0))
    await db_session.execute(
        text(
            """
            WITH inserted AS (
                INSERT INTO media (
                    id, filename, original_filename, filepath, file_status, file_size,
                    sha256, mime_type, media_type, is_nsfw, is_sensitive,
                    tagging_status, thumbnail_status, poster_status,
                    captured_at, uploaded_at, deleted_at, version
                )
                SELECT
                    gen_random_uuid(),
                    'nsfw_' || i || '.webp',
                    'nsfw_' || i || '.webp',
                    '/tmp/nsfw_' || i || '.webp',
                    'available',
                    1,
                    md5('nsfw_' || i),
                    'image/webp',
                    'IMAGE',
                    (i % 2 = 0),
                    false,
                    'DONE',
                    'DONE',
                    'NOT_APPLICABLE',
                    now(),
                    now(),
                    CASE WHEN i % 2 = 1 THEN now() ELSE NULL END,
                    1
                FROM generate_series(1, 2100) AS i
                RETURNING id
            )
            INSERT INTO media_embeddings (media_id, embedding, model_version)
            SELECT id, CAST(:vec AS vector), 'test_v1'
            FROM inserted
            """
        ),
        {"vec": closer_vec},
    )

    accessible_ids: list[uuid.UUID] = []
    for idx in range(5):
        item = await make_media(tagging_status=TaggingStatus.DONE)
        vec = _vector(1.0, 0.2 if idx < 3 else 0.3 + 0.05 * idx, 0.0)
        await repo.upsert(media_id=item.id, embedding=vec, model_version="test_v1")
        accessible_ids.append(item.id)
    await db_session.flush()

    async def collect_via_repo() -> list[tuple[uuid.UUID, float]]:
        collected: list[tuple[uuid.UUID, float]] = []
        after = None
        while True:
            page = await repo.accessible_neighbor_page(
                media_id=target.id,
                user=viewer,
                limit=2,
                model_version="test_v1",
                after=after,
                min_similarity=0.5,
            )
            if not page:
                return collected
            collected.extend((row.media_id, row.distance) for row in page)
            after = (page[-1].distance, page[-1].media_id)

    async def collect_via_exact() -> list[tuple[uuid.UUID, float]]:
        collected: list[tuple[uuid.UUID, float]] = []
        after = None
        while True:
            rows = (
                (
                    await db_session.execute(
                        text(ACCESSIBLE_NEIGHBOR_PAGE_SQL),
                        {
                            "media_id": target.id,
                            "show_nsfw": False,
                            "show_sensitive": False,
                            "max_distance": 0.5,
                            "limit": 2,
                            "model_version": "test_v1",
                            "after_distance": after[0] if after else None,
                            "after_id": after[1] if after else None,
                        },
                    )
                )
                .mappings()
                .all()
            )
            if not rows:
                return collected
            collected.extend((row["media_id"], float(row["distance"])) for row in rows)
            after = (float(rows[-1]["distance"]), rows[-1]["media_id"])

    repo_results = await collect_via_repo()
    exact_results = await collect_via_exact()
    assert [mid for mid, _ in repo_results] == [mid for mid, _ in exact_results]
    assert set(mid for mid, _ in repo_results) == set(accessible_ids)

    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    hnsw_results = await collect_via_repo()
    assert [mid for mid, _ in hnsw_results] == [mid for mid, _ in exact_results]
