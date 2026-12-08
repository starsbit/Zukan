from __future__ import annotations

import io
import shutil
import uuid
import zipfile
import tempfile
from typing import BinaryIO
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from backend.app.config import settings
from backend.app.storage.filesystem import filesystem_for_path
from backend.app.storage.io import run_storage_io
from backend.app.utils.library_paths import (
    resolve_media_path,
    contained_path,
    root_path,
)
from backend.app.models.media import Media, MediaType
from backend.app.utils.media_detection import (
    SUPPORTED_MEDIA_TYPES,
    resolve_supported_media_type,
)

ALLOWED_MIME_TYPES: dict[str, tuple[str, MediaType]] = {
    mime_type: (supported.extension, supported.media_type)
    for mime_type, supported in SUPPORTED_MEDIA_TYPES.items()
}

THUMB_EXT = ".webp"


@dataclass(frozen=True)
class SavedUpload:
    path: Path
    sha256: str
    file_size: int
    media_type: MediaType
    mime_type: str


def shard_path(file_id: uuid.UUID, ext: str) -> Path:
    hex_id = file_id.hex
    return (
        settings.storage_dir / "uploads" / hex_id[:2] / f"{hex_id}{ext}"
        if settings.library_paths_relative
        else settings.storage_dir / hex_id[:2] / f"{hex_id}{ext}"
    )


def thumbnail_path(file_id: uuid.UUID) -> Path:
    hex_id = file_id.hex
    return (
        contained_path(
            root_path(),
            f"{settings.generated_files_dir}/thumbnails/{hex_id[:2]}/{hex_id}{THUMB_EXT}",
        )
        if settings.library_paths_relative
        else settings.storage_dir / hex_id[:2] / f"{hex_id}_thumb{THUMB_EXT}"
    )


def poster_path(file_id: uuid.UUID) -> Path:
    hex_id = file_id.hex
    return (
        contained_path(
            root_path(),
            f"{settings.generated_files_dir}/posters/{hex_id[:2]}/{hex_id}{THUMB_EXT}",
        )
        if settings.library_paths_relative
        else settings.storage_dir / hex_id[:2] / f"{hex_id}_poster{THUMB_EXT}"
    )


def preview_path(file_id: uuid.UUID) -> Path:
    hex_id = file_id.hex
    return (
        contained_path(
            root_path(),
            f"{settings.generated_files_dir}/previews/{hex_id[:2]}/{hex_id}{THUMB_EXT}",
        )
        if settings.library_paths_relative
        else settings.storage_dir / hex_id[:2] / f"{hex_id}_preview{THUMB_EXT}"
    )


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def finalize_media_file(path: Path) -> None:
    # Compatibility for callers that only need a read-back check. Share ACLs
    # belong to the operator; never change file permissions to mask a failure.
    with path.open("rb") as stream:
        stream.read(1)


def _save_stream(source, declared_mime_type, source_name) -> SavedUpload | None:
    source.seek(0)
    header = source.read(65536)
    supported_type = resolve_supported_media_type(
        header,
        declared_mime_type=declared_mime_type,
        source_name=source_name,
    )
    if supported_type is None:
        return None
    source.seek(0)
    path = shard_path(uuid.uuid4(), supported_type.extension)
    size, digest = filesystem_for_path(path).write_stream(source, path)
    return SavedUpload(
        path=path,
        sha256=digest,
        file_size=size,
        media_type=supported_type.media_type,
        mime_type=supported_type.canonical_mime_type,
    )


async def save_upload(upload: UploadFile) -> SavedUpload | None:
    # UploadFile is already spooled by Starlette. Copy and hash incrementally;
    # large NAS uploads must not be loaded into application memory in full.
    return await run_storage_io(
        _save_stream,
        upload.file,
        upload.content_type or "",
        upload.filename,
    )


async def save_bytes(
    content: bytes,
    declared_mime_type: str | None = None,
    source_name: str | None = None,
) -> SavedUpload | None:
    return await run_storage_io(
        _save_stream,
        io.BytesIO(content),
        declared_mime_type,
        source_name,
    )


def _remove_media_paths(primary: Path, *extras: Path | None) -> None:
    seen: set[Path] = set()
    for candidate in (primary, *extras):
        if candidate is None or candidate in seen:
            continue
        seen.add(candidate)
        filesystem = filesystem_for_path(candidate)
        filesystem.remove(filesystem.relative(candidate))
    try:
        primary.parent.rmdir()
    except OSError:
        pass


def delete_media_files(
    filepath: str,
    poster_path_str: str | None = None,
    thumbnail_path_str: str | None = None,
    preview_path_str: str | None = None,
) -> None:
    _remove_media_paths(
        resolve_media_path(filepath),
        resolve_media_path(poster_path_str) if poster_path_str else None,
        resolve_media_path(thumbnail_path_str) if thumbnail_path_str else None,
        resolve_media_path(preview_path_str) if preview_path_str else None,
    )


def delete_file(filepath: str) -> None:
    primary = resolve_media_path(filepath)
    extras: list[Path] = []
    try:
        file_id = uuid.UUID(primary.stem)
    except ValueError:
        file_id = None
    if file_id is not None:
        poster = poster_path(file_id)
        extras.extend(
            [
                thumbnail_path(file_id),
                poster,
                poster.with_suffix(".png"),
                preview_path(file_id),
                primary.with_name(f"{primary.stem}_thumb{THUMB_EXT}"),
                primary.with_name(f"{primary.stem}_poster{THUMB_EXT}"),
                primary.with_name(f"{primary.stem}_poster.png"),
                primary.with_name(f"{primary.stem}_preview{THUMB_EXT}"),
            ]
        )
    _remove_media_paths(primary, *extras)


class _ZipSink(io.RawIOBase):
    """Unseekable write target: zipfile then emits data descriptors, so the
    archive can be streamed while it is being built."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._pending = 0
        self._pos = 0

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        data = bytes(b)
        self._chunks.append(data)
        self._pending += len(data)
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    @property
    def pending(self) -> int:
        return self._pending

    def drain(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        self._pending = 0
        return data


ZIP_STREAM_CHUNK = 1024 * 1024


METADATA_ARCHIVE_NAME = "metadata.json"


def _unique_archive_names(rows: list[Media], reserved: tuple[str, ...] = ()):
    seen: dict[str, int] = {name: 0 for name in reserved}
    for media in rows:
        name = media.filename
        if name in seen:
            seen[name] += 1
            stem, _, ext = name.rpartition(".")
            name = f"{stem}_{seen[name]}.{ext}" if ext else f"{name}_{seen[name]}"
        else:
            seen[name] = 0
        yield media, name


def iter_zip_media(
    rows: list[Media],
    chunk_size: int = ZIP_STREAM_CHUNK,
    metadata: dict | None = None,
):
    """Yield a ZIP archive of ``rows`` chunk by chunk.

    Nothing is buffered beyond ``chunk_size`` per file, so the first bytes go
    out immediately and memory stays flat no matter how large the selection is.
    It is a sync generator: StreamingResponse runs it in the threadpool.

    With ``metadata`` (media id -> dict), a ``metadata.json`` describing every
    file in the archive is written last, keyed by its name inside the ZIP.
    """
    sink = _ZipSink()
    reserved = (METADATA_ARCHIVE_NAME,) if metadata is not None else ()
    written: list[tuple[Media, str]] = []
    missing: list[Media] = []
    with zipfile.ZipFile(
        sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True
    ) as zf:
        for media, name in _unique_archive_names(rows, reserved):
            path = resolve_media_path(media.filepath)
            try:
                src = open(path, "rb")
            except FileNotFoundError:
                filesystem_for_path(path).snapshot()
                missing.append(media)
                continue
            with src:
                zinfo = zipfile.ZipInfo.from_file(path, arcname=name)
                zinfo.compress_type = zipfile.ZIP_STORED
                with zf.open(zinfo, "w") as dest:
                    while chunk := src.read(chunk_size):
                        dest.write(chunk)
                        if sink.pending >= chunk_size:
                            yield sink.drain()
            written.append((media, name))
            if sink.pending >= chunk_size:
                yield sink.drain()
        if metadata is not None:
            zf.writestr(
                METADATA_ARCHIVE_NAME,
                _metadata_document(written, missing, metadata),
                compress_type=zipfile.ZIP_DEFLATED,
            )
    if tail := sink.drain():
        yield tail


def _metadata_document(written, missing, metadata: dict) -> str:
    import json
    from datetime import UTC, datetime

    items = []
    for media, name in written:
        entry = {"file": name, "filename": media.filename}
        entry.update(metadata.get(media.id) or {"id": str(media.id)})
        items.append(entry)
    document = {
        "generator": "zukan",
        "generated_at": datetime.now(UTC).isoformat(),
        "count": len(items),
        "items": items,
    }
    if missing:
        document["missing"] = [
            {"id": str(m.id), "filename": m.filename} for m in missing
        ]
    return json.dumps(document, ensure_ascii=False, indent=2)


def zip_media(rows: list[Media]) -> BinaryIO:
    """Build the whole archive into a (spooled) temporary file."""
    buf = tempfile.SpooledTemporaryFile(
        max_size=8 * 1024 * 1024, dir=settings.processing_temp_dir
    )
    try:
        for chunk in iter_zip_media(rows):
            buf.write(chunk)
        buf.seek(0)
        return buf
    except BaseException:
        buf.close()
        raise
