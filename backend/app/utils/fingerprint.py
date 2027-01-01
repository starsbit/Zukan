"""Perceptual fingerprints for finding look-alike media.

The pHash is the classic DCT hash: a 32x32 grayscale copy, a 2D DCT, and one
bit per low-frequency coefficient (8x8) above their median. Re-encoded,
resized or lightly edited copies of a picture land within a few bits of each
other; so do variant sets (the same CG or sprite with another expression).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

import numpy as np
from PIL import Image, ImageOps

PHASH_BITS = 64
_DCT_SIZE = 32
_LOW_FREQ = 8
# DCT-II basis; a constant scale factor doesn't matter for the median split.
_k = np.arange(_DCT_SIZE)
_DCT_MATRIX = np.cos(np.pi * (2 * _k[None, :] + 1) * _k[:, None] / (2 * _DCT_SIZE))


def compute_phash(image: Image.Image) -> str:
    """Return the 64-bit pHash of ``image`` as 16 lowercase hex digits."""
    img = ImageOps.exif_transpose(image)
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        # Flatten transparency onto white so sprites on transparent canvases
        # hash by their drawing, not by whatever the hidden pixels contain.
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(background, rgba)
    gray = img.convert("L").resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS)
    pixels = np.asarray(gray, dtype=np.float64)
    dct = _DCT_MATRIX @ pixels @ _DCT_MATRIX.T
    low = dct[:_LOW_FREQ, :_LOW_FREQ].flatten()
    bits = low > np.median(low)
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return f"{value:016x}"


def phash_distance(left: str, right: str) -> int:
    return (int(left, 16) ^ int(right, 16)).bit_count()


def _chunk_bounds(chunks: int) -> list[tuple[int, int]]:
    base, extra = divmod(PHASH_BITS, chunks)
    bounds = []
    start = 0
    for index in range(chunks):
        width = base + (1 if index < extra else 0)
        bounds.append((start, width))
        start += width
    return bounds


def close_phash_pairs(
    items: Iterable[tuple[object, str]], max_distance: int
) -> Iterator[tuple[object, object, int]]:
    """Yield (key_a, key_b, distance) for every pair within ``max_distance`` bits.

    Uses multi-index hashing: split the 64 bits into ``max_distance + 1``
    chunks; by the pigeonhole principle two hashes within the distance share
    at least one chunk exactly, so only items sharing a chunk are compared.
    """
    entries = [(key, int(value, 16)) for key, value in items if value]
    if max_distance < 0 or not entries:
        return
    bounds = _chunk_bounds(max(1, min(max_distance + 1, PHASH_BITS)))
    buckets: dict[tuple[int, int], list[int]] = {}
    for index, (_, value) in enumerate(entries):
        for chunk, (start, width) in enumerate(bounds):
            part = (value >> start) & ((1 << width) - 1)
            buckets.setdefault((chunk, part), []).append(index)
    seen: set[tuple[int, int]] = set()
    for members in buckets.values():
        if len(members) < 2:
            continue
        for i, left in enumerate(members):
            left_value = entries[left][1]
            for right in members[i + 1 :]:
                pair = (left, right)
                if pair in seen:
                    continue
                seen.add(pair)
                distance = (left_value ^ entries[right][1]).bit_count()
                if distance <= max_distance:
                    yield entries[left][0], entries[right][0], distance
