r"""把一张方图转成多尺寸 .ico（Windows 应用图标）。

用法：
    python tools\make_ico.py <源图> [-o app\assets\icon.ico] [--sizes 16,24,32,48,64,128,256] [--square] [--png-out 预览.png]

- 用 Pillow 生成；16/24/32 这三是任务栏、标题栏真正会用到的小尺寸，必须带上。
- --square：先居中裁成正方形（源图不是 1:1 时用）。
"""
from __future__ import annotations

import argparse
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("-o", "--out", default="app/assets/icon.ico")
    ap.add_argument("--sizes", default="16,24,32,48,64,128,256")
    ap.add_argument("--square", action="store_true", help="先居中裁正方形")
    ap.add_argument("--png-out", default="", help="顺便存一张 256 预览 PNG")
    a = ap.parse_args(argv)

    from PIL import Image

    src = Path(a.src)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    im = Image.open(src)
    im = im.convert("RGBA")
    if a.square and im.width != im.height:
        side = min(im.width, im.height)
        left = (im.width - side) // 2
        top = (im.height - side) // 2
        im = im.crop((left, top, left + side, top + side))
    sizes = sorted({int(x) for x in a.sizes.split(",") if x.strip()})
    big = im.resize((max(sizes), max(sizes)), Image.LANCZOS)
    big.save(out, format="ICO", sizes=[(s, s) for s in sizes])
    print(f"WROTE {out} {out.stat().st_size}B sizes={sizes} from {src.name} {im.width}x{im.height}")
    if a.png_out:
        p = Path(a.png_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        big.save(p, format="PNG")
        print(f"WROTE {p} {p.stat().st_size}B")
    # 自检：ico 里确实有每个尺寸
    with Image.open(out) as chk:
        got = sorted(chk.info.get("sizes") or [])
    print("ICO sizes:", got)
    return 0 if all((s, s) in got for s in sizes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
