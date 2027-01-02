from __future__ import annotations

from PIL import Image


def has_transparency(image: Image.Image) -> bool:
    """True when some pixel is see-through; an alpha channel that is all opaque doesn't count."""
    if image.mode not in ("RGBA", "LA", "PA") and "transparency" not in image.info:
        return False
    return image.convert("RGBA").getchannel("A").getextrema()[0] < 255


def flatten_onto_white(image: Image.Image) -> Image.Image:
    """Put a transparent picture on a white canvas; opaque ones come back as they are.

    Converting straight to RGB or L drops the alpha channel and shows whatever
    colour the hidden pixels carry, which is black for most exported sprites.
    """
    if not has_transparency(image):
        return image
    rgba = image.convert("RGBA")
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(background, rgba).convert("RGB")
