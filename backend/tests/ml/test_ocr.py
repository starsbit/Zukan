from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.models.media import MediaType
from PIL import Image

from backend.app.ml.ocr import TesseractOCR, _merge_ocr_chunks, _normalize_ocr_text, _prepare_ocr_variants
from backend.app.config import settings


def test_normalize_and_merge_ocr_chunks():
    assert _normalize_ocr_text("  a\n\tb  ") == "a b"
    assert _normalize_ocr_text(None) == ""

    merged = _merge_ocr_chunks(["  one ", "one", "two", " "])
    assert merged == "one\ntwo"
    assert _merge_ocr_chunks([]) is None


@pytest.mark.asyncio
async def test_extract_text_short_circuits_when_disabled_or_unloaded(tmp_path):
    source = tmp_path / "img.png"
    source.write_text("x")

    ocr = TesseractOCR()
    with patch("backend.app.ml.ocr.settings.ocr_enabled", False):
        assert await ocr.extract_text(str(source), MediaType.IMAGE) is None

    with patch("backend.app.ml.ocr.settings.ocr_enabled", True):
        assert await ocr.extract_text(str(source), MediaType.IMAGE) is None


@pytest.mark.asyncio
async def test_extract_text_uses_frames_and_cleans_temp_files(tmp_path):
    source = tmp_path / "source.png"
    frame1 = tmp_path / "frame1.png"
    frame2 = tmp_path / "frame2.png"
    for p in (source, frame1, frame2):
        p.write_text("x")

    ocr = TesseractOCR()
    ocr._pytesseract = object()

    class _Loop:
        async def run_in_executor(self, executor, fn, arg):
            return fn(arg)

    calls = []

    def fake_sync(path: str):
        calls.append(Path(path).name)
        return {"frame1.png": "hello", "frame2.png": "world", "source.png": "source"}.get(Path(path).name)

    with patch("backend.app.ml.ocr.settings.ocr_enabled", True), patch(
        "backend.app.ml.ocr.asyncio.get_running_loop", return_value=_Loop()
    ), patch("backend.app.ml.ocr.sample_media_frames", return_value=[frame1, frame2]), patch(
        "backend.app.ml.ocr.cleanup_sampled_frames"
    ) as cleanup:
        ocr._extract_text_sync = fake_sync
        text = await ocr.extract_text(str(source), MediaType.VIDEO)

    assert text == "hello\nworld"
    assert calls == ["frame1.png", "frame2.png"]
    cleanup.assert_called_once_with([frame1, frame2])


def test_ocr_load_success_and_failure_paths(monkeypatch):
    ocr = TesseractOCR()

    class _PyTesseract:
        @staticmethod
        def get_tesseract_version():
            return "5.0"

    def import_ok(name, *args, **kwargs):
        if name == "pytesseract":
            return _PyTesseract
        return __import__(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=import_ok):
        ocr.load()
    assert ocr._pytesseract is _PyTesseract

    def import_fail(name, *args, **kwargs):
        if name == "pytesseract":
            raise RuntimeError("missing")
        return __import__(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=import_fail):
        ocr.load()
    assert ocr._pytesseract is None


def test_prepare_ocr_variants_downscales_and_uses_single_fast_pass_by_default(monkeypatch):
    image = Image.new("RGB", (4000, 2000), color="white")

    monkeypatch.setattr(settings, "ocr_max_image_dimension", 1000)
    monkeypatch.setattr(settings, "ocr_autocontrast_variant_enabled", False)

    variants = _prepare_ocr_variants(image)

    assert len(variants) == 1
    assert variants[0].size == (1000, 500)


def test_prepare_ocr_variants_can_include_autocontrast(monkeypatch):
    image = Image.new("RGB", (100, 50), color="white")

    monkeypatch.setattr(settings, "ocr_max_image_dimension", 1000)
    monkeypatch.setattr(settings, "ocr_autocontrast_variant_enabled", True)

    variants = _prepare_ocr_variants(image)

    assert len(variants) == 2


def _tesseract_data(words):
    """words: (text, conf, line_num)"""
    return {
        "text": [w for w, _, _ in words],
        "conf": [c for _, c, _ in words],
        "block_num": [1 for _ in words],
        "par_num": [1 for _ in words],
        "line_num": [line for _, _, line in words],
    }


def test_confident_text_drops_line_art_noise(monkeypatch):
    from backend.app.ml.ocr import _confident_text

    monkeypatch.setattr(settings, "ocr_min_confidence", 70.0)
    monkeypatch.setattr(settings, "ocr_min_chars", 6)
    noise = _tesseract_data(
        [("Ss", 95, 1), ("ZS", 91, 1), ("a", 96, 1), ("い", 92, 2), ("アノ", 88, 2), ("Vegas", 30, 3)]
    )
    assert _confident_text(noise) == ""


def test_confident_text_keeps_real_japanese_and_english(monkeypatch):
    from backend.app.ml.ocr import _confident_text

    monkeypatch.setattr(settings, "ocr_min_confidence", 70.0)
    monkeypatch.setattr(settings, "ocr_min_chars", 6)
    data = _tesseract_data(
        [
            ("涼宮ハルヒ", 91, 1),
            ("の", 85, 1),
            ("憂鬱", 90, 1),
            ("Special", 93, 2),
            ("Interview", 88, 2),
            ("x", 95, 2),
            ("garbage", 20, 2),
        ]
    )
    assert _confident_text(data) == "涼宮ハルヒの憂鬱\nSpecial Interview"


def test_extract_text_sync_uses_word_boxes(monkeypatch, tmp_path):
    source = tmp_path / "img.png"
    Image.new("RGB", (40, 20), "white").save(source)
    monkeypatch.setattr(settings, "ocr_min_confidence", 70.0)
    monkeypatch.setattr(settings, "ocr_min_chars", 6)
    monkeypatch.setattr(settings, "ocr_autocontrast_variant_enabled", False)

    class _Fake:
        class Output:
            DICT = "dict"

        @staticmethod
        def image_to_data(image, lang, config, timeout, output_type):
            assert output_type == "dict"
            return _tesseract_data([("Hello", 95, 1), ("world", 90, 1), ("zz", 99, 2)])

    ocr = TesseractOCR()
    ocr._pytesseract = _Fake
    assert ocr._extract_text_sync(str(source)) == "Hello world"


def test_confident_text_keeps_japanese_split_into_short_words(monkeypatch):
    from backend.app.ml.ocr import _confident_text

    monkeypatch.setattr(settings, "ocr_min_confidence", 70.0)
    monkeypatch.setattr(settings, "ocr_min_chars", 6)
    # What Tesseract really returns for this sentence.
    words = ["今日", "は", "いい", "天気", "で", "すね"]
    assert _confident_text(_tesseract_data([(w, 91, 1) for w in words])) == "今日はいい天気ですね"
    # Three stray kana on a line are still line art, however many lines there are.
    noise = [(w, 92, line) for line in range(1, 6) for w in ("い", "アノ")]
    assert _confident_text(_tesseract_data(noise)) == ""


def test_ocr_variants_show_dark_text_on_transparent_canvas(monkeypatch):
    monkeypatch.setattr(settings, "ocr_autocontrast_variant_enabled", False)
    monkeypatch.setattr(settings, "ocr_max_image_dimension", 1000)
    image = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    image.paste((0, 0, 0, 255), (10, 5, 20, 15))
    on_white, as_stored = _prepare_ocr_variants(image)
    assert on_white.getextrema() == (0, 255)
    assert as_stored.getextrema() == (0, 0)
    assert len(_prepare_ocr_variants(Image.new("RGBA", (40, 20), "white"))) == 1
    assert len(_prepare_ocr_variants(Image.new("RGB", (40, 20), "white"))) == 1


def test_ocr_variants_follow_exif_rotation(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ocr_autocontrast_variant_enabled", False)
    monkeypatch.setattr(settings, "ocr_max_image_dimension", 1000)
    source = Image.new("RGB", (40, 20), "white")
    exif = source.getexif()
    exif[0x0112] = 6
    source.save(tmp_path / "phone.jpg", exif=exif)
    with Image.open(tmp_path / "phone.jpg") as image:
        assert [variant.size for variant in _prepare_ocr_variants(image)] == [(20, 40)]
