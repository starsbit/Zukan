from __future__ import annotations

from urllib.parse import quote


def attachment_disposition(filename: str) -> str:
    """Content-Disposition for a download; headers are latin-1, so other names use RFC 5987."""
    quoted = quote(filename, safe="")
    if filename.isascii() and filename.isprintable():
        return f'attachment; filename="{filename}"'
    return f"attachment; filename*=UTF-8''{quoted}"
