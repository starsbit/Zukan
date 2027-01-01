from PIL import Image, ImageDraw

from backend.app.utils.fingerprint import close_phash_pairs, compute_phash, phash_distance


def _picture(size=(300, 200), shift=0, color="white"):
    image = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(image)
    w, h = size
    draw.ellipse((w * 0.1 + shift, h * 0.1, w * 0.6 + shift, h * 0.8), fill="red")
    draw.rectangle((w * 0.65, h * 0.2, w * 0.9, h * 0.9), fill="blue")
    return image


def test_phash_is_stable_under_resize_and_reencode():
    original = _picture()
    smaller = original.resize((150, 100))
    value = compute_phash(original)
    assert len(value) == 16
    assert phash_distance(value, compute_phash(smaller)) <= 2
    assert phash_distance(value, compute_phash(original.convert("P"))) <= 4


def test_phash_separates_different_pictures():
    left = compute_phash(_picture())
    right = compute_phash(Image.new("RGB", (300, 200), "black").rotate(0))
    other = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(other).rectangle((0, 0, 150, 200), fill="black")
    assert phash_distance(left, compute_phash(other)) > 10
    assert right  # a flat image still hashes


def test_transparent_canvas_is_flattened_onto_white():
    rgba = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).ellipse((40, 40, 160, 160), fill=(255, 0, 0, 255))
    flat = Image.new("RGB", (200, 200), "white")
    ImageDraw.Draw(flat).ellipse((40, 40, 160, 160), fill=(255, 0, 0))
    assert phash_distance(compute_phash(rgba), compute_phash(flat)) <= 2


def test_close_pairs_finds_exactly_the_pairs_within_distance():
    base = 0xF0F0F0F0F0F0F0F0
    items = [
        ("a", f"{base:016x}"),
        ("b", f"{base ^ 0b11:016x}"),
        ("c", f"{base ^ 0b1111:016x}"),
        ("d", f"{base ^ ((1 << 64) - 1):016x}"),
        ("e", ""),
    ]
    found = {(a, b): d for a, b, d in close_phash_pairs(items, 4)}
    assert found == {("a", "b"): 2, ("a", "c"): 4, ("b", "c"): 2}
    assert {(a, b) for a, b, _ in close_phash_pairs(items, 0)} == set()
    assert list(close_phash_pairs([], 4)) == []
