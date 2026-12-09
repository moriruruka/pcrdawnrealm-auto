"""生成项目图标：assets/brand-512.png 与 assets/brand-256.png（纯 Pillow 绘制，不含任何游戏素材）。

图形语言：深蓝紫圆角方块 + 六边形回廊（底部留一个缺口）+ 中心五角星 + 从缺口通向星的金色路径与紫色节点。
全程 1024 画，最后 LANCZOS 缩到 512 / 256，边缘干净、不糊。

用法：
    python tools/make_logo.py            # 写到 assets/
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "assets"
S = 1024                                   # 画布（超采样）
BG_TOP = (18, 20, 52)
BG_BOT = (42, 30, 84)
RING = (247, 197, 96)
RING_DEEP = (196, 148, 62)
PATH = (255, 232, 166)
STAR_FILL = (255, 233, 176)
STAR_EDGE = (247, 189, 88)
NODE = (142, 126, 255)
GLOW = (255, 206, 120)


def gradient(size: int) -> Image.Image:
    """竖向渐变（上深下浅一点点），顶部再压一层极淡的高光。"""
    img = Image.new("RGB", (1, size))
    px = img.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = tuple(int(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOT))
    img = img.resize((size, size), Image.BICUBIC)
    halo = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(halo)
    d.ellipse((-size * 0.35, -size * 0.55, size * 0.85, size * 0.45), fill=26)
    halo = halo.filter(__import__("PIL.ImageFilter", fromlist=["GaussianBlur"]).GaussianBlur(size / 18))
    return Image.composite(Image.new("RGB", (size, size), (58, 48, 110)), img, halo)


def rounded_mask(size: int, radius: float) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m


def hexagon(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    """六个顶点，尖朝上（i=0 顶点，i=3 底点）。"""
    pts = []
    for i in range(6):
        a = math.radians(-90 + i * 60)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def star(cx: float, cy: float, r_out: float, r_in: float, rot: float = -90.0) -> list[tuple[float, float]]:
    pts = []
    for i in range(10):
        r = r_out if i % 2 == 0 else r_in
        a = math.radians(rot + i * 36)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def draw(size: int) -> Image.Image:
    blur = __import__("PIL.ImageFilter", fromlist=["GaussianBlur"]).GaussianBlur
    img = gradient(size).convert("RGBA")
    mask = rounded_mask(size, radius=0.225 * size)
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    base.paste(img, (0, 0), mask)

    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    cx = cy = size / 2.0
    R = 0.350 * size
    w = max(3, int(0.042 * size))
    cap = w / 2.0
    p = hexagon(cx, cy, R)

    # 六边形回廊：整圈画满，只有底点（i=3）附近留一道缺口当门
    def lerp(a, b, t):
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    edge_list = [(0, 1, 1.0), (1, 2, 1.0), (5, 0, 1.0), (4, 5, 1.0), (2, 3, 0.70), (3, 4, 0.70)]
    ends = []
    for a, b, t in edge_list:
        q = lerp(p[a], p[b], t)
        d.line([p[a], q], fill=RING, width=w)
        ends.append(p[a]); ends.append(q)
    seen = set()
    for x, y in ends:
        key = (round(x, 1), round(y, 1))
        if key in seen:
            continue
        seen.add(key)
        d.ellipse((x - cap, y - cap, x + cap, y + cap), fill=RING)

    # 门里往上的金色路径，顶端一颗紫点（走到星星脚下）
    y_in = cy + R - 0.028 * size
    y_tip = cy + 0.150 * size
    seg_w = max(3, int(w * 0.62))
    d.line([(cx, y_in), (cx, y_tip)], fill=PATH, width=seg_w)
    d.ellipse((cx - seg_w / 2, y_in - seg_w / 2, cx + seg_w / 2, y_in + seg_w / 2), fill=PATH)
    r_dot = 0.032 * size
    d.ellipse((cx - r_dot, y_tip - r_dot, cx + r_dot, y_tip + r_dot), fill=NODE)
    r_core = r_dot * 0.40
    d.ellipse((cx - r_core, y_tip - r_core, cx + r_core, y_tip + r_core), fill=(214, 206, 255))

    # 中心五角星（先填、再描一圈同色系深金，保证缩到 256 也清楚）
    sc_x, sc_y = cx, cy - 0.055 * size
    so, si = 0.155 * size, 0.066 * size
    poly = star(sc_x, sc_y, so, si)
    d.polygon(poly, fill=STAR_FILL)
    d.line(poly + [poly[0]], fill=STAR_EDGE, width=max(3, int(0.011 * size)), joint="curve")

    # 只在整体外缘加一层很淡的光，前景保持锐利
    glow = layer.filter(blur(0.014 * size))
    glow.putalpha(glow.getchannel("A").point(lambda v: int(v * 0.5)))
    out = Image.alpha_composite(base, glow)
    out = Image.alpha_composite(out, layer)
    out.putalpha(Image.composite(out.getchannel("A"), Image.new("L", (size, size), 0), mask))
    return out


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    big = draw(S)
    for name, px in (("brand-512.png", 512), ("brand-256.png", 256)):
        p = OUT_DIR / name
        big.resize((px, px), Image.LANCZOS).save(p, optimize=True)
        print(f"  {p.relative_to(ROOT)}  {p.stat().st_size:,} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())