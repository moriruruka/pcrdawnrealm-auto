"""项目路径与运行环境目录。

桌面版在工程根目录 state 下保存设置、缓存和战斗模拟程序。独立源码版仍兼容原来的运行路径。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_NAME = "xinlongniang-pcr"


def runtime_dir() -> Path:
    """优先使用显式运行目录，桌面版使用本工程的 state。"""
    env = os.environ.get("LNPCR_RUNTIME")
    if env:
        p = Path(env)
    elif (PROJECT_ROOT.parent / "desktop").is_dir() or (PROJECT_ROOT.parent / "runtime").is_dir():
        p = PROJECT_ROOT.parent / "state"
    elif os.environ.get("LOCALAPPDATA"):
        p = Path(os.environ["LOCALAPPDATA"]) / RUNTIME_NAME
    else:  # 非 Windows（只在开发自测时用到）
        p = Path.home() / ".cache" / RUNTIME_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def tmp_dir() -> Path:
    p = runtime_dir() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def devmode(root: Path | None = None) -> bool:
    """开发版 = 带着 tools/dev 这个文件夹（正式版不带它）。"""
    return ((root or PROJECT_ROOT) / "tools" / "dev").is_dir()


def logs_dir() -> Path:
    p = PROJECT_ROOT / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def is_ascii(s: object) -> bool:
    try:
        str(s).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False
