"""Draw the phone app icons (issue #33): ``phone_app/icons/*.png``.

The mark is the Wortbäume brand (a root with three dashed branches), cream on
teal.  Run once after changing it::

    python scripts/make_phone_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "phone_app" / "icons"
BG = (15, 122, 108)        # --sep in word_trees/styles.css
INK = (255, 253, 249)      # --card


def _bezier(p0, p1, p2, p3, steps=200):
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        yield (u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
               u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1])


def _line(p0, p1, steps=200):
    for i in range(steps + 1):
        t = i / steps
        yield (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)


def _dashed(draw, pts, width, dash, gap):
    """Round-capped dashes: stamp discs along the path while 'on'."""
    pts = list(pts)
    r = width / 2
    run, on = 0.0, True
    for a, b in zip(pts, pts[1:]):
        run += ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
        if on:
            draw.ellipse((b[0] - r, b[1] - r, b[0] + r, b[1] + r), fill=INK)
        if run >= (dash if on else gap):
            run, on = 0.0, not on


def draw_icon(size: int, *, maskable: bool) -> Image.Image:
    s = 4                                   # supersample, then downscale
    big = size * s
    img = Image.new("RGB", (big, big), BG)
    d = ImageDraw.Draw(img)
    # The 32×32 brand mark, scaled into the safe zone (80 % for maskable icons).
    box = big * (0.62 if maskable else 0.74)
    off = (big - box) / 2
    k = box / 32

    def P(x, y):
        return (off + x * k, off + y * k)

    w = max(2, round(2.2 * k))
    dash, gap = 2.5 * k, 2.2 * k
    root = P(11, 16)
    _dashed(d, _bezier(root, P(17, 16), P(17, 6), P(24, 6)), w, dash, gap)
    _dashed(d, _line(root, P(24, 16)), w, dash, gap)
    _dashed(d, _bezier(root, P(17, 16), P(17, 26), P(24, 26)), w, dash, gap)
    for (x, y, r) in ((7, 16, 4), (26, 6, 2.5), (26, 16, 2.5), (26, 26, 2.5)):
        cx, cy = P(x, y)
        d.ellipse((cx - r * k, cy - r * k, cx + r * k, cy + r * k), fill=INK)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        draw_icon(size, maskable=False).save(OUT / f"icon-{size}.png", optimize=True)
    draw_icon(512, maskable=True).save(OUT / "icon-maskable-512.png", optimize=True)
    draw_icon(180, maskable=False).save(OUT / "apple-touch-icon.png", optimize=True)
    print(f"Icons written to {OUT}")


if __name__ == "__main__":
    main()
