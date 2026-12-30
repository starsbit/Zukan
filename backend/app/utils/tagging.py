from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from typing import Protocol

NSFW_RATING_TAGS = {"rating:questionable", "rating:explicit"}
NSFW_HINT_TAGS = {
    "nsfw",
    "explicit",
    "questionable",
    "nude",
    "nudity",
    "sexually_suggestive",
    "nipples",
    "areolae",
    "penis",
    "pussy",
    "vagina",
    "sex",
    "censored",
    "uncensored",
}
SENSITIVE_HINT_TAGS = {
    "sensitive",
}
NON_SERIES_NAMES = {"original"}

# Character tags carry a qualifier in brackets, e.g. saber_(fate). The qualifier is
# often a short form of the series (fate) or not a series at all (female, 1st_costume).
# Short forms map to the copyright tag the tagger itself emits.
SERIES_QUALIFIER_ALIASES = {
    "fate": "fate_(series)",
    "re:zero": "re:zero_kara_hajimeru_isekai_seikatsu",
    "umineko": "umineko_no_naku_koro_ni",
    "higurashi": "higurashi_no_naku_koro_ni",
    "air": "air_(visual_novel)",
    "aria": "aria_(manga)",
    "maidragon": "kobayashi-san_chi_no_maidragon",
    "konosuba": "kono_subarashii_sekai_ni_shukufuku_wo!",
    "danmachi": "dungeon_ni_deai_wo_motomeru_no_wa_machigatteiru_darou_ka",
    "kancolle": "kantai_collection",
    "nyaruko-san": "haiyore!_nyaruko-san",
    "monogatari": "monogatari_(series)",
    "psg": "panty_&_stocking_with_garterbelt",
    "nikke": "goddess_of_victory:_nikke",
    "neptunia": "neptune_(series)",
    "xenoblade": "xenoblade_chronicles_(series)",
    "girls'_frontline_2": "girls'_frontline_2:_exilium",
    "touhou_bougetsushou": "touhou",
    "alice_in_wonderland": "alice's_adventures_in_wonderland",
    "cyberpunk": "cyberpunk_(series)",
}
NON_SERIES_QUALIFIERS = {
    "character",
    "female",
    "male",
    "slime",
    "ghost",
    "spirit",
    "goth",
    "append",
    "demi-servant",
    "fairy_tale_character",
    "magical_girl",
    "angel's_song",
}
_NON_SERIES_QUALIFIER_PATTERN = re.compile(
    r"^(?:\d+(?:st|nd|rd|th)_costume|(?:first|second|third|final)_ascension|ver\..*)$"
)


def series_name_from_qualifier(qualifier: str) -> str | None:
    key = qualifier.strip().casefold()
    if not key or key in NON_SERIES_QUALIFIERS or _NON_SERIES_QUALIFIER_PATTERN.match(key):
        return None
    return SERIES_QUALIFIER_ALIASES.get(key, qualifier.strip())


class TaggerBackendName(str, enum.Enum):
    wd_v3 = "wd_v3"
    pixai_v1_336_int8 = "pixai_v1_336_int8"


@dataclass(frozen=True)
class TagPrediction:
    name: str
    category: int
    confidence: float


@dataclass(frozen=True)
class TaggingResult:
    predictions: list[TagPrediction]
    is_nsfw: bool
    is_sensitive: bool = False


class TaggerBackend(Protocol):
    def load(self) -> None: ...
    async def predict(self, image_path: str) -> TaggingResult: ...


def derive_character_name(predictions: list[TagPrediction]) -> str | None:
    character_predictions = [p for p in predictions if p.category == 4]
    if not character_predictions:
        return None
    return max(character_predictions, key=lambda p: p.confidence).name


def extract_series_name_from_character_tag(character_name: str) -> str | None:
    match = re.match(r"^.+?_\(([^()]+)\)$", character_name.strip())
    if match is None:
        return None
    series_name = match.group(1).strip()
    return series_name or None


def derive_series_predictions(predictions: list[TagPrediction]) -> list[TagPrediction]:
    series_by_name: dict[str, TagPrediction] = {}

    def _store(prediction: TagPrediction) -> None:
        key = prediction.name.casefold()
        if key in NON_SERIES_NAMES:
            return
        existing = series_by_name.get(key)
        if existing is None or prediction.confidence > existing.confidence:
            series_by_name[key] = prediction

    for prediction in predictions:
        if prediction.category == 3:
            _store(prediction)
    # When the tagger predicted copyright tags, a character qualifier only raises the
    # confidence of one of them; otherwise it would add short forms like "fate" next to
    # "fate_(series)". Without copyright tags (e.g. WD tagger) qualifiers are the only source.
    known_series = set(series_by_name)
    for prediction in predictions:
        if prediction.category != 4:
            continue
        qualifier = extract_series_name_from_character_tag(prediction.name)
        series_name = series_name_from_qualifier(qualifier) if qualifier is not None else None
        if series_name is None:
            continue
        if known_series and series_name.casefold() not in known_series:
            continue
        _store(TagPrediction(name=series_name, category=3, confidence=prediction.confidence))

    return sorted(series_by_name.values(), key=lambda p: p.confidence, reverse=True)


def tag_names_mark_nsfw(tag_names: list[str]) -> bool:
    normalized = {t.strip().lower() for t in tag_names if t.strip()}
    return bool(normalized & NSFW_RATING_TAGS or normalized & NSFW_HINT_TAGS)


def tag_names_mark_sensitive(tag_names: list[str]) -> bool:
    normalized = {t.strip().lower() for t in tag_names if t.strip()}
    return bool(normalized & SENSITIVE_HINT_TAGS)


def aggregate_tagging_results(results: list[TaggingResult]) -> TaggingResult:
    tag_map: dict[str, TagPrediction] = {}
    for result in results:
        for prediction in result.predictions:
            existing = tag_map.get(prediction.name)
            if existing is None or prediction.confidence > existing.confidence:
                tag_map[prediction.name] = prediction
    predictions = sorted(tag_map.values(), key=lambda p: p.confidence, reverse=True)
    return TaggingResult(
        predictions=predictions,
        is_nsfw=any(r.is_nsfw for r in results) or tag_names_mark_nsfw([p.name for p in predictions]),
        is_sensitive=any(r.is_sensitive for r in results) or tag_names_mark_sensitive([p.name for p in predictions]),
    )
