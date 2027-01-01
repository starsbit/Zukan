from __future__ import annotations
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.app.errors.error import AppError
from backend.app.services.media.url_fetch import fetch_url_as_bytes

class _FakeStreamResponse:
    def __init__(self, *, status_code: int = 200, headers: dict | None = None, chunks: list[bytes] | None = None):
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = chunks or [b"chunk"]

    async def aiter_bytes(self, chunk_size: int = 65536):
        for chunk in self._chunks:
            yield chunk

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

def _mock_client(response: _FakeStreamResponse) -> MagicMock:
    client = MagicMock()
    client.stream = MagicMock(return_value=response)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "0.0.0.0", "10.1.2.3", "100.64.0.1", "::1", "::", "::ffff:192.168.1.1"]
)
def test_private_addresses_are_blocked(address):
    from backend.app.services.media import url_fetch

    with patch.object(url_fetch.socket, "getaddrinfo", return_value=[(0, 0, 0, "", (address, 0))]):
        with pytest.raises(AppError):
            url_fetch._check_ssrf("https://example.com/a.jpg")


@pytest.mark.asyncio
@pytest.mark.parametrize("trusted", [False, True])
async def test_redirect_to_a_private_address(monkeypatch, trusted):
    import httpx

    from backend.app.services.media import url_fetch

    def answer(request):
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"location": "http://router.lan/secret"})
        return httpx.Response(200, content=b"private")

    client = httpx.AsyncClient
    monkeypatch.setattr(
        url_fetch.httpx,
        "AsyncClient",
        lambda **options: client(transport=httpx.MockTransport(answer), **options),
    )
    monkeypatch.setattr(
        url_fetch.socket,
        "getaddrinfo",
        lambda host, port: [
            (0, 0, 0, "", ("93.184.216.34" if host == "public.example" else "192.168.1.1", 0))
        ],
    )
    fetch = fetch_url_as_bytes("https://public.example/a.jpg", max_size_bytes=100, trusted=trusted)
    if trusted:
        assert (await fetch)[0] == b"private"
    else:
        with pytest.raises(AppError) as blocked:
            await fetch
        assert blocked.value.status_code == 422
