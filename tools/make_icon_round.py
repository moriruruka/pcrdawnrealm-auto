# -*- coding: utf-8 -*-
r"""把方图里的圆形徽章裁成圆形图标（外面透明，不留圆角方框的边）。

用法：python tools\make_icon_round.py <源图> [-o app/assets/icon.ico] [--pad 4]
源图要求：深色底 + 金框圆形徽章（自动找金色像素的外接框）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (16, 24, 32, 48, 64, 128, 256)


def gold_mask(im: Image.Image) -> list[tuple[int, int]]:
    w, h = im.size
    px = im.load()
    pts = []
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y][:3]
            if r > 140 and g > 95 and b < 150 and (r - b) > 45 and (r - g) < 110:
                pts.append((x, y))
    if not pts:
        raise SystemExit("没找到金色徽章像素（阈值不符）")
    return pts


def round_icon(src: Path, pad: int) -> Image.Image:
    im = Image.open(src).convert("RGB")
    pts = gold_mask(im)
    x0 = min(p[0] for p in pts); x1 = max(p[0] for p in pts)
    y0 = min(p[1] for p in pts); y1 = max(p[1] for p in pts)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    half = max(x1 - x0, y1 - y0) / 2.0 + pad
    box = (int(round(cx - half)), int(round(cy - half)),
           int(round(cx + half)), int(round(cy + half)))
    crop = im.crop(box)
    n = crop.size[0]
    # 4 倍超采样画圆，边缘才不毛糙
    big = crop.resize((n * 4, n * 4), Image.LANCZOS)
    mask = Image.new("L", (n * 4, n * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, n * 4 - 1, n * 4 - 1), fill=255)
    mask = mask.resize((n, n), Image.LANCZOS)
    out = crop.convert("RGBA")
    out.putalpha(mask)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("-o", "--out", default=str(Path(__file__).resolve().parent.parent / "app" / "assets" / "icon.ico"))
    ap.add_argument("--pad", type=int, default=4, help="圆框外再留几像素，避免描边被切")
    ap.add_argument("--png-out", default=None)
    a = ap.parse_args(argv)
    src = Path(a.src)
    img = round_icon(src, a.pad)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="ICO", sizes=[(s, s) for s in SIZES])
    png = Path(a.png_out) if a.png_out else out.with_name("icon_256.png")
    img.resize((256, 256), Image.LANCZOS).save(png)
    # 回读校验
    chk = Image.open(out)
    got = sorted(chk.info.get("sizes", set()))
    print(f"wrote {out} ({out.stat().st_size} B) sizes={got}")
    print(f"wrote {png} ({png.stat().st_size} B)")
    if sorted(s for s, _ in got) != list(SIZES):
        print("!! 尺寸不全", got)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
