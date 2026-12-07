from __future__ import annotations
from collections import Counter, defaultdict
import math
import re
from typing import Any
from backend.app.models.media import Media
from backend.app.models.tags import MediaTag

TOKEN_RE = re.compile("[a-z0-9]+")
TAG_SIMILARITY_THRESHOLD = 0.34


class MediaSimilarityMatcher:
    def _media(self, candidate: Any) -> Media:
        return candidate.media if hasattr(candidate, "media") else candidate

    def build_batch_tag_counts(self, candidates: list[Any]) -> Counter[str]:
        tag_counts: Counter[str] = Counter()
        for candidate in candidates:
            for tag_name, _, _ in self.iter_groupable_tags(candidate):
                tag_counts[tag_name] += 1
        return tag_counts

    def pair_similarity(
        self,
        left: Any,
        right: Any,
        batch_tag_counts: Counter[str],
        batch_size: int,
    ) -> float:
        left_tags = self.tag_weight_map(left, batch_tag_counts, batch_size)
        right_tags = self.tag_weight_map(right, batch_tag_counts, batch_size)
        similarity = self.weighted_jaccard(left_tags, right_tags)
        if similarity >= TAG_SIMILARITY_THRESHOLD:
            similarity += 0.08

        left_media = self._media(left)
        right_media = self._media(right)
        if left_media.phash and left_media.phash == right_media.phash:
            similarity += 0.22

        similarity += 0.16 * self.token_jaccard(
            self.ocr_tokens(left_media.ocr_text),
            self.ocr_tokens(right_media.ocr_text),
        )
        similarity += 0.24 * self.token_jaccard(
            self.entity_tokens(left_media),
            self.entity_tokens(right_media),
        )
        return min(similarity, 0.99)

    def iter_groupable_tags(
        self,
        candidate: Any,
        *,
        include_common: bool = False,
    ) -> list[tuple[str, MediaTag, float]]:
        media = self._media(candidate)
        tags: list[tuple[str, MediaTag, float]] = []
        for media_tag in media.media_tags:
            tag = media_tag.tag
            normalized = self.normalize_token(tag.name)
            if not normalized or tag.category == 9:
                continue
            if not include_common and tag.category == 5:
                continue

            category_weight = {
                0: 1.0,
                3: 1.35,
                4: 1.45,
                5: 0.45,
            }.get(tag.category, 0.75)
            confidence_weight = 0.6 + (media_tag.confidence or 0.0)
            tags.append((normalized, media_tag, category_weight * confidence_weight))
        return tags

    def tag_weight_map(
        self,
        candidate: Any,
        batch_tag_counts: Counter[str],
        batch_size: int,
    ) -> dict[str, float]:
        weights: dict[str, float] = {}
        common_threshold = max(3, math.ceil(batch_size * 0.6))
        for normalized, _, weight in self.iter_groupable_tags(candidate):
            if batch_tag_counts[normalized] >= common_threshold:
                continue
            weights[normalized] = max(weights.get(normalized, 0.0), weight)
        return weights

    def shared_tag_weights(self, candidates: list[Any]) -> dict[int, float]:
        if len(candidates) < 2:
            return {}

        tag_weights: dict[int, float] = defaultdict(float)
        tag_counts: Counter[int] = Counter()
        for candidate in candidates:
            per_candidate_weights: dict[int, float] = {}
            for _, media_tag, weight in self.iter_groupable_tags(candidate):
                tag_id = int(media_tag.tag_id)
                per_candidate_weights[tag_id] = max(
                    per_candidate_weights.get(tag_id, 0.0), weight
                )
            for tag_id, weight in per_candidate_weights.items():
                tag_counts[tag_id] += 1
                tag_weights[tag_id] += weight

        shared = {
            tag_id: tag_weights[tag_id] * (tag_counts[tag_id] / len(candidates))
            for tag_id in tag_counts
            if tag_counts[tag_id] >= 2
        }
        if not shared:
            return {}

        sorted_shared = sorted(shared.items(), key=lambda item: (-item[1], item[0]))[:6]
        return dict(sorted_shared)

    def entity_tokens(self, media_or_candidate: Any) -> set[str]:
        media = self._media(media_or_candidate)
        tokens: set[str] = set()
        for entity in media.entities:
            normalized = self.normalize_token(entity.name)
            if normalized:
                tokens.add(normalized)
        return tokens

    def ocr_tokens(self, text: str | None) -> set[str]:
        if not text:
            return set()
        return {token for token in TOKEN_RE.findall(text.casefold()) if len(token) >= 3}

    def weighted_jaccard(
        self, left: dict[str, float], right: dict[str, float]
    ) -> float:
        if not left or not right:
            return 0.0
        keys = set(left) | set(right)
        intersection = sum(
            min(left.get(key, 0.0), right.get(key, 0.0)) for key in keys
        )
        union = sum(max(left.get(key, 0.0), right.get(key, 0.0)) for key in keys)
        return intersection / union if union else 0.0

    def token_jaccard(self, left: set[str], right: set[str]) -> float:
        if not left or not right:
            return 0.0
        return len(left & right) / len(left | right)

    def normalize_token(self, value: str | None) -> str:
        if not value:
            return ""
        normalized = " ".join(TOKEN_RE.findall(value.replace("_", " ").casefold()))
        return normalized.strip()
