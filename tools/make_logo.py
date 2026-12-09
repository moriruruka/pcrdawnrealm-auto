# -*- coding: utf-8 -*-
"""生成项目图标：纯 Pillow 画，不含任何游戏素材。

    python tools/make_logo.py

输出 assets/brand-512.png、assets/brand-256.png；再跑 tools/make_icon.py 出 assets/app.ico。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "assets"

S = 1024                      # 超采样画布
BG_TOP = (26, 28, 58)
BG_BOT = (46, 35, 82)
RING = (239, 196, 110)
RING_SOFT = (239, 196, 110, 90)
GLOW = (255, 208, 120)
STAR_HI = (255, 240, 204)
STAR_LO = (240, 193, 104)
STAR_EDGE = (222, 168, 78)


def rounded_mask(size: int, radius: float) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), radius=int(radius), fill=255)
    return m


def gradient(size: int, top, bot) -> Image.Image:
    g = Image.new("RGB", (1, size))
    px = g.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
    return g.resize((size, size), Image.BILINEAR)


def star_points(cx: float, cy: float, r_out: float, r_in: float, n: int = 5) -> list[tuple[float, float]]:
    pts = []
    for i in range(n * 2):
        r = r_out if i % 2 == 0 else r_in
        a = -math.pi / 2 + i * math.pi / n
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def build(size: int) -> Image.Image:
    k = size / S
    base = gradient(size, BG_TOP, BG_BOT).convert("RGBA")

    # 顶部一层很淡的高光，让纯色背景不那么闷
    sheen = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).ellipse((-0.55 * size, -0.95 * size, 1.55 * size, 0.55 * size), fill=(255, 255, 255, 16))
    sheen = sheen.filter(ImageFilter.GaussianBlur(0.16 * size))
    base = Image.alpha_composite(base, sheen)

    cx = cy = size / 2.0

    # 细外环 + 更细的内环
    ring = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(ring)
    r1 = 0.372 * size
    w1 = max(2, int(0.019 * size))
    d.ellipse((cx - r1, cy - r1, cx + r1, cy + r1), outline=RING + (228,), width=w1)
    r2 = 0.318 * size
    w2 = max(1, int(0.007 * size))
    d.ellipse((cx - r2, cy - r2, cx + r2, cy + r2), outline=RING_SOFT, width=w2)
    base = Image.alpha_composite(base, ring)

    # 星后面的光晕
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(glow).polygon(star_points(cx, cy, 0.300 * size, 0.140 * size), fill=GLOW + (70,))
    glow = glow.filter(ImageFilter.GaussianBlur(0.030 * size))
    base = Image.alpha_composite(base, glow)

    # 星本身：竖向渐变 + 描边
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).polygon(star_points(cx, cy, 0.195 * size, 0.082 * size), fill=255)
    fill = gradient(size, STAR_HI, STAR_LO).convert("RGBA")
    star = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    star.paste(fill, (0, 0), mask)
    edge = ImageDraw.Draw(star)
    edge.polygon(star_points(cx, cy, 0.195 * size, 0.082 * size), outline=STAR_EDGE + (255,), width=max(2, int(0.006 * size)))
    base = Image.alpha_composite(base, star)

    base.putalpha(rounded_mask(size, 0.235 * size))
    return base


def main() -> None:
    OUT_DIR.mkdir(exist_ok=True)
    big = build(S)
    for name, px in (("brand-512.png", 512), ("brand-256.png", 256)):
        img = big.resize((px, px), Image.LANCZOS)
        img.save(OUT_DIR / name, optimize=True)
        print(f"{name} {px}x{px} {(OUT_DIR / name).stat().st_size:,}B")


if __name__ == "__main__":
    main()