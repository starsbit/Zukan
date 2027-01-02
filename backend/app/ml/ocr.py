from __future__ import annotations
from backend.app.storage.io import run_storage_io
from backend.app.utils.library_paths import resolve_media_path

import asyncio
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

from backend.app.config import settings
from backend.app.models.media import MediaType
from backend.app.utils.frame_sampling import cleanup_sampled_frames, sample_media_frames
from backend.app.utils.image_alpha import flatten_onto_white, has_transparency

_executor = ThreadPoolExecutor(max_workers=settings.ocr_executor_workers)
_whitespace_re = re.compile(r"\s+")
logger = logging.getLogger(__name__)

# Bump when the OCR pipeline changes in a way that makes old results worth
# redoing; the OCR refresh worker re-reads media with another version.
OCR_VERSION = "3-cjk-lines"

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f\uac00-\ud7af]")
_WORD_CORE_RE = re.compile(r"[^\w\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f\uac00-\ud7af]+")

# Tesseract splits Japanese into words of one or two characters, so a line of
# it is recognised by how many CJK characters it holds rather than by a long word.
_MIN_CJK_LINE_CHARS = 4


class TesseractOCR:
    def __init__(self) -> None:
        self._pytesseract = None

    def load(self) -> None:
        try:
            import pytesseract  # type: ignore

            # Verify both Python wrapper and system binary are callable.
            pytesseract.get_tesseract_version()
            self._pytesseract = pytesseract
            logger.info("OCR backend initialized with Tesseract")
        except Exception:
            self._pytesseract = None
            logger.warning("OCR backend unavailable; pytesseract import or tesseract binary check failed", exc_info=True)

    def _extract_text_sync(self, image_path: str) -> str | None:
        if self._pytesseract is None:
            return None

        with Image.open(image_path) as image:
            variants = _prepare_ocr_variants(image)

            best_text = ""
            for variant in variants:
                data = self._pytesseract.image_to_data(
                    variant,
                    lang=settings.ocr_languages,
                    config=settings.ocr_tesseract_config,
                    timeout=settings.ocr_timeout_seconds,
                    output_type=self._pytesseract.Output.DICT,
                )
                cleaned = _normalize_ocr_text(_confident_text(data))
                if cleaned and len(cleaned) > len(best_text):
                    best_text = cleaned

            if not best_text:
                return None
            return best_text[: settings.ocr_max_chars]

    async def extract_text(self, media_path: str, media_type: MediaType) -> str | None:
        if not settings.ocr_enabled:
            logger.debug("OCR skipped because OCR_ENABLED is false")
            return None
        if self._pytesseract is None:
            logger.debug("OCR skipped because backend is not initialized")
            return None

        loop = asyncio.get_running_loop()
        source_path = resolve_media_path(media_path)
        frames = await run_storage_io(sample_media_frames, media_path, media_type, sample_count=settings.ocr_sample_frames)
        frame_paths = frames or [source_path]

        try:
            texts = await asyncio.gather(
                *[loop.run_in_executor(_executor, self._extract_text_sync, str(fp)) for fp in frame_paths]
            )
            extracted = [t for t in texts if t]
            return _merge_ocr_chunks(extracted)
        finally:
            await run_storage_io(cleanup_sampled_frames, [frame for frame in frames if frame != source_path])


def _word_core(word: str) -> str:
    return _WORD_CORE_RE.sub("", word)


def _is_meaningful_word(word: str) -> bool:
    core = _word_core(word)
    if not core:
        return False
    if _CJK_RE.search(core):
        return True
    if core.isdigit():
        return len(core) >= 3
    # Short Latin fragments (SS, NN, aX...) are almost always line-art noise.
    return len(core) >= 3 and any(ch.isalpha() for ch in core)


def _is_text_line(words: list[str]) -> bool:
    # Real text lines carry at least one longer word; lines made only of lone
    # kana or 2-letter hits are what Tesseract "reads" in hair and shading.
    if any(len(_word_core(word)) >= 3 for word in words):
        return True
    return sum(len(_CJK_RE.findall(word)) for word in words) >= _MIN_CJK_LINE_CHARS


def _join_words(words: list[str]) -> str:
    out = ""
    for word in words:
        if out and not (_CJK_RE.match(word[0]) and _CJK_RE.match(out[-1])):
            out += " "
        out += word
    return out


def _int_at(values, index: int) -> int:
    try:
        return int(values[index])
    except (IndexError, TypeError, ValueError):
        return 0


def _confident_text(data: dict) -> str:
    """Rebuild OCR text from Tesseract word boxes, keeping only confident words.

    Illustrations make Tesseract "read" hair strands and line art as random
    letters at low confidence; dropping those words (and lines left with
    nothing meaningful) removes most of that noise while real captions,
    signs and speech bubbles stay.
    """
    min_confidence = float(settings.ocr_min_confidence)
    lines: dict[tuple[int, int, int], list[str]] = {}
    texts = data.get("text") or []
    confidences = data.get("conf") or []
    for index, raw_word in enumerate(texts):
        word = (raw_word or "").strip()
        if not word:
            continue
        try:
            confidence = float(confidences[index])
        except (IndexError, TypeError, ValueError):
            continue
        if confidence < min_confidence or not _is_meaningful_word(word):
            continue
        key = (
            _int_at(data.get("block_num"), index),
            _int_at(data.get("par_num"), index),
            _int_at(data.get("line_num"), index),
        )
        lines.setdefault(key, []).append(word)
    text_lines = [words for _, words in sorted(lines.items()) if _is_text_line(words)]
    meaningful_chars = sum(len(_word_core(word)) for words in text_lines for word in words)
    if meaningful_chars < max(1, int(settings.ocr_min_chars)):
        return ""
    return "\n".join(_join_words(words) for words in text_lines)


def _normalize_ocr_text(text: str | None) -> str:
    if not text:
        return ""
    return _whitespace_re.sub(" ", text).strip()


def _merge_ocr_chunks(chunks: list[str]) -> str | None:
    if not chunks:
        return None
    merged: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        normalized = _normalize_ocr_text(chunk)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        merged.append(normalized)
    if not merged:
        return None
    return "\n".join(merged)[: settings.ocr_max_chars]


def _prepare_ocr_variants(image: Image.Image) -> list[Image.Image]:
    image = ImageOps.exif_transpose(image)
    sources = [image.convert("L")]
    if has_transparency(image):
        # Dark text on a transparent canvas only shows up on white, light text
        # only on the (usually black) hidden pixels, so read both.
        sources.insert(0, flatten_onto_white(image).convert("L"))

    variants: list[Image.Image] = []
    max_dimension = max(1, settings.ocr_max_image_dimension)
    for grayscale in sources:
        width, height = grayscale.size
        if max(width, height) > max_dimension:
            scale = max_dimension / max(width, height)
            grayscale = grayscale.resize(
                (max(1, round(width * scale)), max(1, round(height * scale))),
                Image.Resampling.LANCZOS,
            )
        variants.append(grayscale)
        if settings.ocr_autocontrast_variant_enabled:
            variants.append(ImageOps.autocontrast(grayscale))
    return variants


def create_ocr_backend() -> TesseractOCR:
    return TesseractOCR()


ocr_backend = create_ocr_backend()
