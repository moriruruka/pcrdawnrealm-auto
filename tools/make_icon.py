"""把 assets/icon-256.png 导出成 Windows 图标 assets/icon.ico（只做格式转换，不重新绘制）。

图标不是本项目另画的：沿用仓库里那张（也是程序窗口一直在用的那张），
所以这里只做格式转换，不生成新图。仓库里已带一份多尺寸 icon.ico，
改了 PNG 才需要重跑这条。

    python tools/make_icon.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "assets" / "icon-256.png"
OUT = ROOT / "assets" / "icon.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def main() -> int:
    try:
        from PIL import Image
    except ImportError:
        print("需要 Pillow：python -m pip install pillow")
        return 1
    if not SRC.exists():
        print(f"找不到 {SRC}")
        return 1
    img = Image.open(SRC)
    img.load()
    img = img.convert("RGBA")
    # 先方形成 256：ico 的每一档都由它缩放，避免各档比例不一致
    side = max(img.size)
    if img.size != (side, side):
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
        img = canvas
    img.save(OUT, format="ICO", sizes=[(s, s) for s in SIZES])
    print(f"{SRC.name} {img.width}×{img.height} → {OUT.relative_to(ROOT)}  {OUT.stat().st_size:,}B  档位 {SIZES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())