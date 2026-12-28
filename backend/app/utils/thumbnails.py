from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import logging
import subprocess
import tempfile
import uuid
from pathlib import Path

from PIL import Image as PILImage, ImageOps

from backend.app.config import settings
from backend.app.storage.filesystem import filesystem_for_path, StorageUnavailable
from backend.app.models.media import MediaType
from backend.app.utils.library_paths import stored_path
from backend.app.utils.media_metadata import (
    _extract_still_image_metadata,
    _safe_float,
    probe_media,
)
from backend.app.utils.storage import (
    ffmpeg_available,
    poster_path,
    preview_path,
    thumbnail_path,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GeneratedMediaAssets:
    poster_path: str | None = None
    thumbnail_path: str | None = None
    preview_path: str | None = None
    preview_width: int | None = None
    preview_height: int | None = None
    dominant_color: str | None = None


def extract_dominant_color(img: PILImage.Image) -> str:
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    small = rgb.resize((32, 32), PILImage.Resampling.BILINEAR)
    quantized = small.quantize(colors=8, method=PILImage.Quantize.MEDIANCUT)
    palette = quantized.getpalette()
    counts = quantized.getcolors(maxcolors=256)
    if not palette or not counts:
        return "#000000"
    _, dominant_idx = max(counts, key=lambda item: item[0])
    base = dominant_idx * 3
    if base + 2 >= len(palette):
        return "#000000"
    r, g, b = palette[base], palette[base + 1], palette[base + 2]
    return f"#{r:02x}{g:02x}{b:02x}"


def generate_preview_and_color(
    source_path: Path,
    file_id: uuid.UUID,
    max_edge: int = 960,
    quality: int = 82,
    decoded: PILImage.Image | None = None,
) -> tuple[str | None, int | None, int | None, str | None]:
    dest = preview_path(file_id)
    try:
        with _opened(source_path, decoded) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            dominant_color = extract_dominant_color(img)
            has_alpha = img.mode in ("RGBA", "LA", "PA") or (
                img.mode in ("P", "RGB", "L") and "transparency" in img.info
            )
            target_mode = "RGBA" if has_alpha else "RGB"
            if img.mode != target_mode:
                img = img.convert(target_mode)
            if max(img.width, img.height) > max_edge:
                preview = ImageOps.contain(
                    img, (max_edge, max_edge), method=PILImage.Resampling.LANCZOS
                )
            else:
                preview = img
            with filesystem_for_path(dest).atomic_output(dest) as output:
                preview.save(output, "WEBP", quality=quality)
            return stored_path(dest), preview.width, preview.height, dominant_color
    except StorageUnavailable:
        raise
    except Exception:
        logger.warning(
            "Preview generation failed source=%s target=%s",
            source_path,
            dest,
            exc_info=True,
        )
        return None, None, None, None


def generate_media_assets(
    filepath: str, media_type: MediaType, file_id: uuid.UUID | None = None
) -> GeneratedMediaAssets:
    resolved_id = file_id or uuid.UUID(Path(filepath).stem)
    source = Path(filepath)
    if media_type == MediaType.IMAGE:
        # Decoding dominates for large images, so both sizes share one decode.
        decoded = _decode_image(source)
        thumb = _generate_square_thumbnail(
            source, thumbnail_path(resolved_id), decoded=decoded
        )
        preview_key, preview_w, preview_h, color = generate_preview_and_color(
            source, resolved_id, decoded=decoded
        )
        return GeneratedMediaAssets(
            poster_path=None,
            thumbnail_path=stored_path(thumb) if thumb else None,
            preview_path=preview_key,
            preview_width=preview_w,
            preview_height=preview_h,
            dominant_color=color,
        )

    poster_dest = poster_path(resolved_id)
    if media_type == MediaType.GIF:
        poster = _extract_gif_poster(source, poster_dest)
    else:
        poster = _extract_video_poster(source, poster_dest)

    if poster is None:
        return GeneratedMediaAssets()

    thumb = _generate_square_thumbnail(poster, thumbnail_path(resolved_id))
    preview_key, preview_w, preview_h, color = generate_preview_and_color(
        poster, resolved_id
    )
    return GeneratedMediaAssets(
        poster_path=stored_path(poster),
        thumbnail_path=stored_path(thumb) if thumb else None,
        preview_path=preview_key,
        preview_width=preview_w,
        preview_height=preview_h,
        dominant_color=color,
    )


def generate_poster_and_thumbnail(
    filepath: str, media_type: MediaType, file_id: uuid.UUID | None = None
) -> tuple[Path | None, Path | None]:
    file_id = file_id or uuid.UUID(Path(filepath).stem)
    if media_type == MediaType.IMAGE:
        thumb = _generate_square_thumbnail(Path(filepath), thumbnail_path(file_id))
        return None, thumb

    if media_type == MediaType.GIF:
        p = poster_path(file_id)
        if _extract_gif_poster(Path(filepath), p) is None:
            return None, None
        thumb = _generate_square_thumbnail(p, thumbnail_path(file_id))
        return p, thumb

    p = poster_path(file_id)
    if _extract_video_poster(Path(filepath), p) is None:
        return None, None
    thumb = _generate_square_thumbnail(p, thumbnail_path(file_id))
    return p, thumb


def generate_thumbnail(source_filepath: str) -> Path | None:
    file_id = uuid.UUID(Path(source_filepath).stem)
    return _generate_square_thumbnail(Path(source_filepath), thumbnail_path(file_id))


def get_media_dimensions(filepath: str) -> tuple[int, int] | None:
    metadata = _extract_still_image_metadata(filepath)
    if metadata.width is None or metadata.height is None:
        return None
    return metadata.width, metadata.height


def _decode_image(source_path: Path) -> PILImage.Image | None:
    try:
        # Not closed here: load() releases the file, and a copy would lose format metadata.
        img = PILImage.open(source_path)
        img.load()
        return img
    except Exception:
        # The generators open the file themselves and report what is wrong with it.
        return None


def _opened(source_path: Path, decoded: PILImage.Image | None):
    return nullcontext(decoded) if decoded is not None else PILImage.open(source_path)


def _generate_square_thumbnail(
    source_path: Path, thumb_path: Path, *, decoded: PILImage.Image | None = None
) -> Path | None:
    try:
        with _opened(source_path, decoded) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            size = settings.thumbnail_size
            canvas = ImageOps.fit(
                img, (size, size), method=PILImage.LANCZOS, centering=(0.5, 0.5)
            )
            with filesystem_for_path(thumb_path).atomic_output(thumb_path) as output:
                canvas.save(output, "WEBP", quality=85)
        return thumb_path
    except StorageUnavailable:
        raise
    except Exception:
        logger.warning(
            "Thumbnail generation failed source=%s target=%s",
            source_path,
            thumb_path,
            exc_info=True,
        )
        return None


def _extract_gif_poster(source_path: Path, dest_path: Path) -> Path | None:
    try:
        with PILImage.open(source_path) as img:
            frame_index = max(0, (getattr(img, "n_frames", 1) - 1) // 2)
            img.seek(frame_index)
            frame = img.convert("RGB")
            with filesystem_for_path(dest_path).atomic_output(dest_path) as output:
                frame.save(output, "WEBP", quality=82)
        return dest_path
    except StorageUnavailable:
        raise
    except Exception:
        logger.warning(
            "GIF poster generation failed source=%s target=%s",
            source_path,
            dest_path,
            exc_info=True,
        )
        return None


def _extract_video_poster(source_path: Path, dest_path: Path) -> Path | None:
    if not ffmpeg_available():
        return None
    payload = probe_media(source_path)
    duration = _safe_float(payload.get("format", {}).get("duration")) or 0.0
    timestamp = duration * 0.5 if duration > 0 else 0.0
    try:
        with tempfile.TemporaryDirectory(dir=settings.processing_temp_dir) as tmpdir:
            tmp_png = Path(tmpdir) / "poster.png"
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    f"{timestamp:.3f}",
                    "-i",
                    str(source_path),
                    "-frames:v",
                    "1",
                    str(tmp_png),
                ],
                capture_output=True,
                text=True,
                timeout=settings.ffmpeg_timeout_seconds,
            )
            if (
                result.returncode != 0
                or not tmp_png.exists()
                or tmp_png.stat().st_size == 0
            ):
                raise ValueError("FFmpeg did not produce a poster")
            with PILImage.open(tmp_png) as img:
                frame = img.convert("RGB")
                with filesystem_for_path(dest_path).atomic_output(dest_path) as output:
                    frame.save(output, "WEBP", quality=82)
    except StorageUnavailable:
        raise
    except (OSError, ValueError, subprocess.TimeoutExpired):
        logger.warning(
            "Video poster generation failed target=%s", dest_path, exc_info=True
        )
        return None
    return dest_path
