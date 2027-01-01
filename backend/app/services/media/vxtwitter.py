from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import httpx

from backend.app.config import settings
from backend.app.errors.error import AppError
from backend.app.errors.upload import vxtwitter_resolve_failed
from backend.app.services.media.url_fetch import fetch_url_as_bytes

# api.vxtwitter.com sits behind Cloudflare, which answers 403 to browser-looking user agents
# that cannot run its JS challenge (Zukan's default Chrome UA); a plain client UA gets the JSON.
_VXTWITTER_USER_AGENT = "Zukan (+https://github.com/starsbit/Zukan)"


def twitter_status_path(url: str) -> str | None:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not re.fullmatch(
        r"(?:(?:www|mobile)\.)?(?:x|twitter|fixupx|fxtwitter|vxtwitter)\.com",
        parsed.hostname or "",
    ):
        return None
    match = re.match(r"/([A-Za-z0-9_]+|i/web)/status/([0-9]+)(?:/|$)", parsed.path)
    if not match:
        return None
    user, status_id = match.groups()
    return f"/{'i' if user == 'i/web' else user}/status/{status_id}"


async def resolve_via_vxtwitter(status_path: str) -> list[str]:
    endpoint = settings.vxtwitter_api_url.rstrip("/") + status_path
    try:
        content, _ = await fetch_url_as_bytes(
            endpoint, max_size_bytes=2 * 1024**2, trusted=True,
            user_agent=_VXTWITTER_USER_AGENT,
        )
        body = json.loads(content)
    except AppError as exc:
        raise AppError(
            502, vxtwitter_resolve_failed,
            "VxTwitter could not resolve this post: "
            + str(exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail),
        ) from exc
    except ValueError as exc:
        raise AppError(502, vxtwitter_resolve_failed, "Invalid VxTwitter response") from exc

    if not isinstance(body, dict):
        raise AppError(502, vxtwitter_resolve_failed, "Invalid VxTwitter response")

    items = body.get("media_extended")
    candidates = body.get("mediaURLs", [])
    if isinstance(items, list) and items:
        candidates = [item.get("url") for item in items if isinstance(item, dict)]
    if not isinstance(candidates, list):
        raise AppError(502, vxtwitter_resolve_failed, "Invalid VxTwitter media list")

    urls = []
    for value in candidates:
        if not isinstance(value, str):
            continue
        try:
            media = httpx.URL(value)
        except httpx.InvalidURL:
            continue
        if media.scheme != "https" or media.host not in ("pbs.twimg.com", "video.twimg.com"):
            continue
        if media.host == "pbs.twimg.com":
            media = media.copy_set_param("name", "orig")
        urls.append(str(media))
    if not urls:
        raise AppError(422, vxtwitter_resolve_failed, "VxTwitter found no downloadable media for this post")
    return urls
