"""Short-lived download links for ZIP archives.

The web app authenticates with a Bearer header, which a plain browser
navigation cannot send. Fetching a multi-GB archive through XHR buffers it in
browser memory and shows no progress, so the client first asks for a link and
then lets the browser download it natively. A link is an unguessable token that
maps to the caller and the media they asked for; it lives in process memory
(single API worker) for a few minutes and may be reused until it expires, so a
browser retry or resume still works.
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

DOWNLOAD_LINK_TTL_SECONDS = 10 * 60
_MAX_LINKS = 256


@dataclass(frozen=True)
class DownloadLink:
    user_id: uuid.UUID
    media_ids: tuple[uuid.UUID, ...]
    filename: str
    expires_at: float


_links: dict[str, DownloadLink] = {}
_lock = threading.Lock()


def _purge(now: float) -> None:
    for token in [t for t, link in _links.items() if link.expires_at <= now]:
        del _links[token]
    while len(_links) >= _MAX_LINKS:
        oldest = min(_links, key=lambda t: _links[t].expires_at)
        del _links[oldest]


def issue_download_link(
    user_id: uuid.UUID, media_ids: list[uuid.UUID], filename: str = "media.zip"
) -> tuple[str, datetime]:
    now = time.time()
    token = secrets.token_urlsafe(32)
    link = DownloadLink(
        user_id=user_id,
        media_ids=tuple(media_ids),
        filename=filename,
        expires_at=now + DOWNLOAD_LINK_TTL_SECONDS,
    )
    with _lock:
        _purge(now)
        _links[token] = link
    return token, datetime.fromtimestamp(link.expires_at, UTC)


def resolve_download_link(token: str) -> DownloadLink | None:
    now = time.time()
    with _lock:
        _purge(now)
        return _links.get(token)


def clear_download_links() -> None:
    with _lock:
        _links.clear()
