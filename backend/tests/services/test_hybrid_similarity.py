from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math

from backend.app.services.hybrid_similarity import (
    DISCOVERY_SAME_SERIES_PENALTY,
    NORMAL_SAME_SERIES_PENALTY,
    HybridSimilarityScorer,
    MediaSimilarityProfile,
    prototype_confidence,
)


def test_hybrid_similarity_uses_visual_tag_color_weights():
    scorer = HybridSimilarityScorer()
    left = MediaSimilarityProfile(
        embedding=[1.0, 0.0],
        tags={"blonde hair", "armor"},
        color_histogram=[1.0, 0.0],
        support_count=10,
    )
    right = MediaSimilarityProfile(
        embedding=[0.8, 0.6],
        tags={"armor", "sword"},
        color_histogram=[0.5, math.sqrt(0.75)],
        support_count=10,
    )

    score = scorer.score(left, right)

    assert round(score.score, 3) == 0.677
    assert score.breakdown.visual == 0.8
    assert round(score.breakdown.tags or 0, 3) == 0.333
    assert round(score.breakdown.color or 0, 3) == 0.5


def test_same_series_penalty_changes_in_discovery_mode():
    scorer = HybridSimilarityScorer()
    left = MediaSimilarityProfile(embedding=[1.0, 0.0], series_names={"fate"}, support_count=10)
    right = MediaSimilarityProfile(embedding=[1.0, 0.0], series_names={"fate"}, support_count=10)

    normal = scorer.score(left, right, discovery_mode=False)
    discovery = scorer.score(left, right, discovery_mode=True)

    assert normal.breakdown.series_penalty == NORMAL_SAME_SERIES_PENALTY
    assert discovery.breakdown.series_penalty == DISCOVERY_SAME_SERIES_PENALTY
    assert normal.score > discovery.score


def test_prototype_confidence_reaches_full_support_at_ten_images():
    assert round(prototype_confidence(1), 3) == 0.289
    assert prototype_confidence(10) == 1.0
    assert prototype_confidence(30) == 1.0


def test_prototype_profile_uses_top_tags_and_support_count():
    scorer = HybridSimilarityScorer()
    profiles = [
        MediaSimilarityProfile(embedding=[1.0, 0.0], tags={"armor", "sword"}, support_count=1),
        MediaSimilarityProfile(embedding=[0.8, 0.6], tags={"armor", "blue eyes"}, support_count=1),
    ]

    prototype = scorer.prototype_profile(profiles)

    assert prototype.support_count == 2
    assert "armor" in prototype.tags
    assert len(prototype.embedding) == 2


def test_color_cache_evicts_least_recently_used_entries(monkeypatch, tmp_path):
    scorer = HybridSimilarityScorer(color_cache_maxsize=2)
    paths = [tmp_path / f"{index}.webp" for index in range(3)]
    for path in paths:
        path.write_bytes(b"img")

    calls: list[str] = []

    def fake_compute(path):
        calls.append(path.name)
        return [float(path.stem[0])]

    monkeypatch.setattr(
        "backend.app.services.hybrid_similarity.compute_color_histogram",
        fake_compute,
    )
    monkeypatch.setattr(
        "backend.app.services.hybrid_similarity.resolve_media_path",
        lambda raw: tmp_path / raw,
    )

    m0 = type("M", (), {"thumbnail_path": "0.webp", "poster_path": None, "filepath": "0.webp"})()
    m1 = type("M", (), {"thumbnail_path": "1.webp", "poster_path": None, "filepath": "1.webp"})()
    m2 = type("M", (), {"thumbnail_path": "2.webp", "poster_path": None, "filepath": "2.webp"})()

    assert scorer.color_histogram_for_media(m0) == [0.0]
    assert scorer.color_histogram_for_media(m1) == [1.0]
    # Touch m0 so m1 becomes least recently used.
    assert scorer.color_histogram_for_media(m0) == [0.0]
    assert scorer.color_histogram_for_media(m2) == [2.0]

    assert list(scorer._color_cache) == [str(paths[0]), str(paths[2])]
    assert calls == ["0.webp", "1.webp", "2.webp"]

    # m1 was evicted and must be recomputed; m0 stays cached.
    assert scorer.color_histogram_for_media(m0) == [0.0]
    assert scorer.color_histogram_for_media(m1) == [1.0]
    assert calls == ["0.webp", "1.webp", "2.webp", "1.webp"]


def test_first_existing_media_image_path_handles_missing_attributes(monkeypatch, tmp_path):
    from backend.app.services.hybrid_similarity import first_existing_media_image_path

    img = tmp_path / "only.webp"
    img.write_bytes(b"img")
    monkeypatch.setattr(
        "backend.app.services.hybrid_similarity.resolve_media_path",
        lambda raw: tmp_path / raw,
    )

    partial = type("Partial", (), {})()
    assert first_existing_media_image_path(partial) is None

    filepath_only = type("FilepathOnly", (), {"filepath": "only.webp"})()
    assert first_existing_media_image_path(filepath_only) == img


def test_color_cache_concurrent_thread_access_is_thread_safe():
    scorer = HybridSimilarityScorer(color_cache_maxsize=8)

    def _worker(worker_id: int) -> None:
        for step in range(200):
            key = f"item-{step % 16}.webp"
            expected = [float((step % 16) + 1)]
            scorer.set_cached_color_histogram(key, expected)
            cached = scorer.get_cached_color_histogram(key)
            if cached is not None:
                assert len(cached) == 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_worker, idx) for idx in range(8)]
        for future in futures:
            future.result()

    assert len(scorer._color_cache) <= 8


def test_media_profile_with_precomputed_histogram_skips_disk_stats(monkeypatch):
    def _fail_disk_stat(_media):
        raise AssertionError("first_existing_media_image_path must not be called")

    monkeypatch.setattr(
        "backend.app.services.hybrid_similarity.first_existing_media_image_path",
        _fail_disk_stat,
    )
    scorer = HybridSimilarityScorer()
    media = type("M", (), {"thumbnail_path": "thumb.webp", "media_tags": [], "entities": []})()

    profile = scorer.media_profile(media, [1.0, 0.0], color_histogram=[0.6, 0.8])
    assert profile.color_histogram == [0.6, 0.8]

    empty_profile = scorer.media_profile(media, [1.0, 0.0], color_histogram=None)
    assert empty_profile.color_histogram == []
