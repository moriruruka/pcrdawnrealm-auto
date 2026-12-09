"""生成本项目的图标（原创，程序画出来的，不引用任何第三方素材）。

画的是"迷宫里的星"：六边形回廊留一个缺口，金色路径从缺口走进去，落在中心那颗星上。
256 / 512 两个尺寸。改颜色、半径这些常量重跑一遍就能换一版：

    python tools/make_logo.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets"
S = 1024                      # 先画大的，缩小当抗锯齿

BG_TOP = (20, 22, 54)
BG_BOT = (40, 28, 78)
RING = (247, 197, 96)
RING_DIM = (176, 132, 64)
ACCENT = (146, 130, 255)
PATH = (255, 231, 160)
STAR = (255, 216, 116)
STAR_CORE = (255, 248, 222)


def hexagon(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    return [(cx + r * math.cos(math.radians(60 * i - 90)), cy + r * math.sin(math.radians(60 * i - 90))) for i in range(6)]


def star_pts(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    pts = []
    for i in range(10):
        rr = r if i % 2 == 0 else r * 0.42
        a = math.radians(36 * i - 90)
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return pts


def background() -> Image.Image:
    img = Image.new("RGB", (S, S), BG_TOP)
    d = ImageDraw.Draw(img)
    for y in range(S):
        t = y / (S - 1)
        d.line([(0, y), (S, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOT)))
    glow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(glow).ellipse((S * 0.16, S * 0.12, S * 0.84, S * 0.82), fill=90)
    glow = glow.filter(ImageFilter.GaussianBlur(S * 0.09))
    return Image.composite(Image.new("RGB", (S, S), (58, 44, 122)), img, glow)


def foreground() -> Image.Image:
    """透明底上画金色装饰，一条线都不模糊——模糊只留给后面的光晕层。"""
    fg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(fg)
    cx = cy = S / 2
    w = int(S * 0.042)
    pts = hexagon(cx, cy, S * 0.335)
    gap = 2                                           # 缺哪一段：2 = 右下这条边
    for i in range(6):
        if i == gap:
            continue
        col = RING if i in (0, 1, 5) else RING_DIM
        d.line([pts[i], pts[(i + 1) % 6]], fill=col, width=w)
    for p in pts:                                     # 每个拐角一个圆头，缺口两端也是圆头
        d.ellipse((p[0] - w * 0.68, p[1] - w * 0.68, p[0] + w * 0.68, p[1] + w * 0.68), fill=RING)
    # 从缺口走进来的路径
    entry = ((pts[gap][0] + pts[gap + 1][0]) / 2, (pts[gap][1] + pts[gap + 1][1]) / 2)
    knee = (cx + S * 0.095, cy + S * 0.195)
    end = (cx + S * 0.020, cy + S * 0.118)
    d.line([entry, knee, end], fill=PATH, width=int(w * 0.42), joint="curve")
    mid = ((knee[0] + end[0]) / 2, (knee[1] + end[1]) / 2)
    d.ellipse((mid[0] - w * 0.26, mid[1] - w * 0.26, mid[0] + w * 0.26, mid[1] + w * 0.26), fill=PATH)
    d.ellipse((entry[0] - w * 0.42, entry[1] - w * 0.42, entry[0] + w * 0.42, entry[1] + w * 0.42), fill=ACCENT)
    d.ellipse((end[0] - w * 0.34, end[1] - w * 0.34, end[0] + w * 0.34, end[1] + w * 0.34), fill=PATH)
    # 中心的星
    d.polygon(star_pts(cx, cy, S * 0.135), fill=STAR)
    d.polygon(star_pts(cx, cy - S * 0.004, S * 0.096), fill=STAR_CORE)
    return fg


def rounded(size: int, radius: int) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m


def compose() -> Image.Image:
    img = background()
    fg = foreground()
    halo = fg.filter(ImageFilter.GaussianBlur(S * 0.030))
    img = Image.composite(Image.new("RGB", (S, S), (255, 214, 130)), img, halo.getchannel("A").point(lambda v: int(v * 0.55)))
    img.paste(fg.convert("RGB"), (0, 0), fg.getchannel("A"))
    out = Image.new("RGB", (S, S), (0, 0, 0))
    out.paste(img, (0, 0), rounded(S, int(S * 0.22)))
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    big = compose()
    for size, name in ((512, "logo_512.png"), (256, "logo_256.png")):
        big.resize((size, size), Image.LANCZOS).save(OUT / name, optimize=True)
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
