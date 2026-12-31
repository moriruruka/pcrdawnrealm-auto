"""定位蓝叠（BlueStacks 5 / NXT）模拟器并提供基于 evdev 的触控接口。

通过注册表、运行中的 HD-Player 进程和 bluestacks.conf 找到安装目录、HD-Adb.exe 与 ADB 端口；
触控走持久 adb shell 向虚拟触摸设备（如 /dev/input/event4）写入标准 Linux input_event 二进制包，
支持真实的按下 / 移动 / 抬起时序（毫秒级延迟，避免 `adb input tap` 的机械特征）。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from longniang_pcr.ops.device import win32
from longniang_pcr.ops.device.adb import Adb

REG_KEYS = (
    r"SOFTWARE\BlueStacks_nxt",
    r"SOFTWARE\BlueStacks_msi5",
    r"SOFTWARE\BlueStacks",
)

# ---------------------------------------------------------------- DPI 感知
# 蓝叠的窗口是按系统缩放放大的（本机 150%：1280×720 的帧落在 2456×1382 的窗口里），
# 而本进程默认 DPI 不感知：ClientRect / PrintWindow 拿到的是系统折算过的尺寸，抓回来
# 的画面是「放大后又裁掉」的（与 ADB 画面一致性只有 0.27），于是「蓝叠窗口截图」这条路
# 一直判失败、退回 ADB PNG（实测 264 ms/帧）。抓屏时把当前线程临时切成 per-monitor
# 感知，几何与像素就都是真实物理像素（实测一致性 0.99998、28 ms/帧）。
# 用线程级接口而不是 SetProcessDpiAwareness：界面（Tk）在别的线程时不受影响，用完还原。
PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


class _dpi_pixels:
    """临时把当前线程切成 per-monitor DPI 感知，退出时还原原来的上下文。"""

    def __enter__(self) -> "_dpi_pixels":
        self.prev: Any = None
        if sys.platform != "win32":
            return self
        try:
            fn = win32.user32.SetThreadDpiAwarenessContext
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_void_p
            self.prev = fn(PER_MONITOR_AWARE_V2)
        except Exception:                     # 老系统没有这个接口：维持原样
            self.prev = None
        return self

    def __exit__(self, *exc: Any) -> bool:
        if self.prev:
            try:
                win32.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(self.prev))
            except Exception:
                pass
        return False


# Linux input_event 常量
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0x00
BTN_TOUCH = 0x014A          # 330
ABS_MT_SLOT = 0x2F          # 47
ABS_MT_POSITION_X = 0x35    # 53
ABS_MT_POSITION_Y = 0x36    # 54
ABS_MT_TRACKING_ID = 0x39   # 57

# 预先生成 0..255 的八进制转义表（用于 mksh 内置 printf，100% 二进制安全）
_OCT = tuple(f"\\{b:03o}" for b in range(256))


@dataclass
class BlueStacksInstall:
    root: Path
    sources: list[str] = field(default_factory=list)
    adb: list[Path] = field(default_factory=list)
    data_dir: Path | None = None
    conf: Path | None = None
    version: str | None = None
    # 兼容 MuMuInstall 的只读字段
    cli: list[Path] = field(default_factory=list)
    dlls: list[Path] = field(default_factory=list)
    vms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "bluestacks",
            "root": str(self.root),
            "sources": self.sources,
            "adb": [str(p) for p in self.adb],
            "data_dir": str(self.data_dir) if self.data_dir else None,
            "conf": str(self.conf) if self.conf else None,
            "version": self.version,
        }


def is_root(d: Path) -> bool:
    try:
        return (d / "HD-Player.exe").exists() or (d / "HD-Adb.exe").exists()
    except OSError:
        return False


def processes() -> list[dict[str, Any]]:
    out = []
    try:
        import psutil
    except Exception:
        return out
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name.startswith("hd-player") or "bluestacks" in name:
                out.append({"pid": p.info["pid"], "name": p.info.get("name"), "exe": p.info.get("exe")})
        except Exception:
            continue
    return out


def registry_entries() -> list[dict[str, str]]:
    if sys.platform != "win32":
        return []
    import winreg

    out: list[dict[str, str]] = []
    for sub in REG_KEYS:
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            vals: dict[str, str] = {"key": sub}
            for name in ("InstallDir", "DataDir", "UserDefinedDir", "Version"):
                try:
                    v, _ = winreg.QueryValueEx(k, name)
                    vals[name] = str(v)
                except OSError:
                    pass
            winreg.CloseKey(k)
            if vals.get("InstallDir"):
                out.append(vals)
                break
    return out


def _find_conf(install_dir: Path, data_dir: Path | None, user_dir: Path | None) -> Path | None:
    cands: list[Path] = []
    if user_dir:
        cands.append(user_dir / "bluestacks.conf")
    if data_dir:
        cands.append(data_dir / "bluestacks.conf")
        cands.append(data_dir.parent / "bluestacks.conf")
    pd = os.environ.get("PROGRAMDATA")
    if pd:
        for name in ("BlueStacks_nxt", "BlueStacks_msi5", "BlueStacks"):
            cands.append(Path(pd) / name / "bluestacks.conf")
    cands.append(install_dir / "bluestacks.conf")
    for p in cands:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _common_dirs() -> list[Path]:
    res = []
    if sys.platform != "win32":
        return res
    for c in "CDEFGHIJ":
        for sub in (r"Program Files\BlueStacks_nxt", r"Program Files\BlueStacks_msi5", r"Program Files\BlueStacks"):
            p = Path(f"{c}:\\{sub}")
            try:
                if is_root(p):
                    res.append(p)
            except OSError:
                continue
    return res


def find_installs(extra: list[str | Path] | None = None) -> tuple[list[BlueStacksInstall], dict[str, Any]]:
    """定位本机的蓝叠安装。优先级：手动指定 > 正在运行的进程 > 注册表 > 常见目录。"""
    clues: dict[str, Any] = {}
    roots: dict[str, list[str]] = {}
    real: dict[str, Path] = {}
    meta: dict[str, dict[str, Any]] = {}

    def add(root: Path | None, src: str) -> None:
        if root is None or not is_root(root):
            return
        key = os.path.normcase(str(root))
        roots.setdefault(key, []).append(src)
        real.setdefault(key, root)

    for e in extra or []:
        p = Path(e)
        add(p if p.is_dir() else p.parent, "手动指定")

    procs = processes()
    clues["processes"] = procs
    for pr in procs:
        if pr.get("exe"):
            add(Path(pr["exe"]).parent, f"进程 {pr['name']}")

    reg = registry_entries()
    clues["registry"] = reg
    for ent in reg:
        r = Path(ent["InstallDir"].rstrip("\\/"))
        add(r, f"注册表 {ent['key']}")
        key = os.path.normcase(str(r))
        m = meta.setdefault(key, {})
        if ent.get("Version"):
            m["version"] = ent["Version"]
        if ent.get("DataDir"):
            m["data_dir"] = Path(ent["DataDir"].rstrip("\\/"))
        if ent.get("UserDefinedDir"):
            m["user_dir"] = Path(ent["UserDefinedDir"].rstrip("\\/"))

    for d in _common_dirs():
        add(d, "常见目录")

    installs: list[BlueStacksInstall] = []
    for key, srcs in roots.items():
        r = real[key]
        m = meta.get(key, {})
        adbs = [p for p in (r / "HD-Adb.exe", r / "adb.exe") if p.exists()]
        conf = _find_conf(r, m.get("data_dir"), m.get("user_dir"))
        installs.append(
            BlueStacksInstall(
                root=r,
                sources=srcs,
                adb=adbs,
                data_dir=m.get("data_dir"),
                conf=conf,
                version=m.get("version"),
            )
        )
    installs.sort(key=lambda i: 0 if any(s.startswith(("进程", "手动")) for s in i.sources) else 1)
    return installs, clues


def parse_conf(conf: Path | None) -> dict[str, Any]:
    """读取 bluestacks.conf 里的 ADB 开关和各实例端口。"""
    out: dict[str, Any] = {"adb_enabled": None, "instances": {}}
    if not conf or not conf.is_file():
        return out
    try:
        text = conf.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    insts: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"')
        if k == "bst.enable_adb_access":
            out["adb_enabled"] = v == "1"
            continue
        m = re.match(r"^bst\.instance\.([^.]+)\.(.+)$", k)
        if not m:
            continue
        name, prop = m.group(1), m.group(2)
        if prop in ("status.adb_port", "adb_port", "display_name", "fb_width", "fb_height", "dpi"):
            d = insts.setdefault(name, {"name": name})
            if prop in ("status.adb_port", "adb_port", "fb_width", "fb_height", "dpi"):
                try:
                    d[prop] = int(v)
                except ValueError:
                    pass
            else:
                d[prop] = v
    out["instances"] = insts
    return out


# ---------------------------------------------------------------- 触控接口


def _pack_octal(events: list[tuple[int, int, int]], is_64bit: bool) -> str:
    fmt = "<qqHHi" if is_64bit else "<IIHHi"
    raw = b"".join(struct.pack(fmt, 0, 0, t, c, v) for t, c, v in events)
    return "".join(_OCT[b] for b in raw)


def detect_touch_device(adb: Adb) -> tuple[str, int, int, int, int]:
    """通过 `getevent -p` 自动找到蓝叠的触摸输入设备和 X/Y 绝对坐标范围。

    返回 (device_path, min_x, max_x, min_y, max_y)。
    """
    out = adb.shell("getevent -p", 15.0)
    devices: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in out.splitlines():
        m = re.match(r"add device \d+:\s*(/dev/input/\S+)", line.strip())
        if m:
            cur = {"path": m.group(1), "name": "", "x": None, "y": None}
            devices.append(cur)
            continue
        if cur is None:
            continue
        mn = re.search(r'name:\s*"([^"]*)"', line)
        if mn:
            cur["name"] = mn.group(1)
            continue
        mabs = re.search(r"\b(0035|0036)\s*:.*?\bmin\s+(-?\d+),\s*max\s+(-?\d+)", line)
        if mabs:
            code, lo, hi = mabs.group(1), int(mabs.group(2)), int(mabs.group(3))
            if code == "0035":
                cur["x"] = (lo, hi)
            else:
                cur["y"] = (lo, hi)

    cands = [d for d in devices if d["x"] and d["y"]]
    if not cands:
        raise RuntimeError("在模拟器里没找到支持多点触控的 /dev/input/event 设备")

    def rank(d: dict[str, Any]) -> int:
        n = d["name"].lower()
        if "bluestacks" in n and "touch" in n:
            return 0
        if "touch" in n:
            return 1
        return 2

    cands.sort(key=rank)
    pick = cands[0]
    return pick["path"], pick["x"][0], pick["x"][1], pick["y"][0], pick["y"][1]


class BlueStacksTouch:
    """面向 Device 层的蓝叠触控实现：接口与 NemuIpc 的触摸方法对齐。"""

    touch_name = "蓝叠触控 (evdev)"
    pinned = False

    def __init__(self, adb: Adb, size: tuple[int, int]):
        self.adb = adb
        self.size = size
        self.dev_path = ""
        self.min_x, self.max_x = 0, 32767
        self.min_y, self.max_y = 0, 32767
        self.is_64bit = True
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._pressed = False
        self._tid = 0
        self._resp: queue.Queue = queue.Queue()   # shell 的输出由专门的线程读进来（见 _reader）
        self.stall_n = 0                          # 等回话超时的次数（2026-12-07：抬手等回话偶尔会卡十几秒）
        self.stall_ms = 0.0                       # 一共卡了多久

    def connect(self) -> "BlueStacksTouch":
        self.dev_path, self.min_x, self.max_x, self.min_y, self.max_y = detect_touch_device(self.adb)
        arch = self.adb.shell("uname -m", 10.0).strip().lower()
        self.is_64bit = "64" in arch
        self._open_shell()
        return self

    def _open_shell(self) -> None:
        self._close_shell()
        cmd = [self.adb.path]
        if self.adb.serial:
            cmd += ["-s", self.adb.serial]
        cmd.append("shell")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        assert proc.stdin is not None and proc.stdout is not None
        self._resp = queue.Queue()                 # 换了新 shell：回话从新的队列里拿
        threading.Thread(target=self._reader, args=(proc,), daemon=True).start()
        init_cmd = f"exec 3>{self.dev_path} && echo __BS_READY__ || echo __BS_FAIL__\n"
        proc.stdin.write(init_cmd.encode("ascii"))
        proc.stdin.flush()
        ok = False
        deadline = time.perf_counter() + 10.0
        while time.perf_counter() < deadline:
            line = self._wait_resp(int(max(50.0, (deadline - time.perf_counter()) * 1000.0)))
            if line is None or line is False:
                break
            s = line.decode("utf-8", "replace").strip()
            if "__BS_READY__" in s:
                ok = True
                break
            if "__BS_FAIL__" in s:
                break
        if not ok:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError(f"无法打开蓝叠触摸设备 {self.dev_path}（请检查 ADB 权限）")
        self._proc = proc

    def _close_shell(self) -> None:
        p, self._proc = self._proc, None
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.write(b"exit\n")
                    p.stdin.flush()
            except Exception:
                pass
            try:
                p.kill()
            except Exception:
                pass
            try:
                p.wait(timeout=2)
            except Exception:
                pass

    def _to_abs(self, x: int, y: int) -> tuple[int, int]:
        w, h = self.size
        w = max(w, 2)
        h = max(h, 2)
        ax = self.min_x + int(round(x * (self.max_x - self.min_x) / (w - 1)))
        ay = self.min_y + int(round(y * (self.max_y - self.min_y) / (h - 1)))
        ax = min(max(ax, self.min_x), self.max_x)
        ay = min(max(ay, self.min_y), self.max_y)
        return ax, ay

    def _reader(self, proc: subprocess.Popen) -> None:
        """把 shell 的输出一行一行塞进队列。读输出放在别的线程里：这个 shell 偶尔十几秒不回话，
        在主线程里等的话手就一直按在屏幕上（2026-12-07 实测最长按住 15.0 秒）。"""
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                self._resp.put(line)
        except Exception:
            pass
        finally:
            self._resp.put(None)                    # shell 断了

    def _wait_resp(self, wait_ms: int):
        """等一行回话：拿到就返回 bytes，超时返回 None，shell 断了返回 False。"""
        deadline = time.perf_counter() + wait_ms / 1000.0
        while True:
            left = deadline - time.perf_counter()
            try:
                item = self._resp.get(timeout=left) if left > 0 else self._resp.get_nowait()
            except queue.Empty:
                return None
            if item is None:
                return False
            if item.strip():
                return item

    def _send(self, events: list[tuple[int, int, int]], wait_ms: int = 400) -> int:
        """发一串触摸事件并等 shell 回一行（最多等 wait_ms 毫秒）。
        返回 0 = 送进去了，-2 = 设备说没写进去，-3 = 没等到回话（事件已经写进设备，多半是回话慢），-1 = 链路坏了。"""
        oct_str = _pack_octal(events, self.is_64bit)
        line = f"printf '{oct_str}' >&3 && echo 0 || echo 1\n".encode("ascii")
        with self._lock:
            for attempt in range(2):
                if self._proc is None or self._proc.poll() is not None:
                    try:
                        self._open_shell()
                    except Exception:
                        return -1
                assert self._proc is not None and self._proc.stdin is not None
                t0 = time.perf_counter()
                try:
                    self._proc.stdin.write(line)
                    self._proc.stdin.flush()
                    resp = self._wait_resp(wait_ms)
                    if resp is None:                # 回话超时：不在这儿等（抬手要紧），记一笔
                        self.stall_n += 1
                        self.stall_ms += (time.perf_counter() - t0) * 1000.0
                        return -3
                    if resp is False:
                        self._close_shell()
                        continue
                    return 0 if resp.strip() == b"0" else -2
                except Exception:
                    self._close_shell()
                    if attempt == 1:
                        return -1
        return -1

    def touch_down(self, x: int, y: int) -> int:
        ax, ay = self._to_abs(x, y)
        if not self._pressed:
            self._tid = (self._tid % 65000) + 1
            evs = [
                (EV_ABS, ABS_MT_SLOT, 0),
                (EV_ABS, ABS_MT_TRACKING_ID, self._tid),
                (EV_KEY, BTN_TOUCH, 1),
                (EV_ABS, ABS_MT_POSITION_X, ax),
                (EV_ABS, ABS_MT_POSITION_Y, ay),
                (EV_SYN, SYN_REPORT, 0),
            ]
            rc = self._send(evs)
            if rc == 0:
                self._pressed = True
            return rc
        evs = [
            (EV_ABS, ABS_MT_POSITION_X, ax),
            (EV_ABS, ABS_MT_POSITION_Y, ay),
            (EV_SYN, SYN_REPORT, 0),
        ]
        return self._send(evs)

    def touch_up(self) -> int:
        evs = [
            (EV_ABS, ABS_MT_TRACKING_ID, -1),
            (EV_KEY, BTN_TOUCH, 0),
            (EV_SYN, SYN_REPORT, 0),
        ]
        rc = self._send(evs)
        self._pressed = False
        return rc

    def disconnect(self) -> None:
        if self._pressed:
            try:
                self.touch_up()
            except Exception:
                pass
        self._close_shell()


# ---------------------------------------------------------------- 窗口高速截图（带 ADB 自动兜底）


PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002
DIB_RGB_COLORS = 0
BI_RGB = 0


if sys.platform == "win32":
    from ctypes import wintypes as _wt

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", _wt.DWORD),
            ("biWidth", _wt.LONG),
            ("biHeight", _wt.LONG),
            ("biPlanes", _wt.WORD),
            ("biBitCount", _wt.WORD),
            ("biCompression", _wt.DWORD),
            ("biSizeImage", _wt.DWORD),
            ("biXPelsPerMeter", _wt.LONG),
            ("biYPelsPerMeter", _wt.LONG),
            ("biClrUsed", _wt.DWORD),
            ("biClrImportant", _wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", _wt.DWORD * 3),
        ]

    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _g32 = ctypes.WinDLL("gdi32", use_last_error=True)

    _u32.PrintWindow.argtypes = [_wt.HWND, _wt.HDC, _wt.UINT]
    _u32.PrintWindow.restype = _wt.BOOL
    _g32.CreateCompatibleDC.argtypes = [_wt.HDC]
    _g32.CreateCompatibleDC.restype = _wt.HDC
    _g32.DeleteDC.argtypes = [_wt.HDC]
    _g32.DeleteDC.restype = _wt.BOOL
    _g32.CreateDIBSection.argtypes = [
        _wt.HDC,
        ctypes.POINTER(_BITMAPINFO),
        _wt.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        _wt.HANDLE,
        _wt.DWORD,
    ]
    _g32.CreateDIBSection.restype = _wt.HBITMAP
    _g32.SelectObject.argtypes = [_wt.HDC, _wt.HGDIOBJ]
    _g32.SelectObject.restype = _wt.HGDIOBJ
    _g32.DeleteObject.argtypes = [_wt.HGDIOBJ]
    _g32.DeleteObject.restype = _wt.BOOL


def find_render_window(aspect: float = 16 / 9) -> tuple[int | None, int | None]:
    """寻找蓝叠（HD-Player.exe）的 16:9 画面子窗口。返回 (render_hwnd, top_hwnd)。"""
    if sys.platform != "win32":
        return None, None
    with _dpi_pixels():                        # 不切 DPI 感知的话，窗口尺寸是系统折算过的（见 _dpi_pixels 注释）
        return _find_render_window(aspect)


def _find_render_window(aspect: float = 16 / 9) -> tuple[int | None, int | None]:
    if sys.platform != "win32":
        return None, None
    pids = {int(p["pid"]) for p in processes() if (p.get("name") or "").lower().startswith("hd-player")}
    if not pids:
        return None, None
    best: tuple[int, int, int, int] | None = None  # (priority, area, render_hwnd, top_hwnd)
    for top in win32.top_windows_of_pids(pids):
        if win32.is_iconic(top):
            continue
        for is_child, h in [(True, c) for c in win32.child_windows(top)] + [(False, top)]:
            if not win32.is_window(h) or not win32.user32.IsWindowVisible(h):
                continue
            area = win32.client_area(h)
            if not area:
                continue
            w, hh = area[2], area[3]
            if w < 640 or hh < 360:
                continue
            if abs(w / hh - aspect) > 0.03:
                continue
            cls = win32.class_name(h).lower()
            # 优先匹配蓝叠渲染子窗口（避开带标题栏和右侧工具栏的顶层窗口）
            prio = 2 if (is_child and ("bluestacks" in cls or "_ctl" in cls)) else (1 if is_child else 0)
            cand = (prio, w * hh, h, top)
            if best is None or cand[:2] > best[:2]:
                best = cand
    if best is None:
        return None, None
    return best[2], best[3]


def _frame_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """把两张图缩到 160×90 灰度后算归一化相关系数（-1..1，同画面对齐时通常 >0.95）。"""
    ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA).astype(np.float32)
    gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA).astype(np.float32)
    ga -= ga.mean()
    gb -= gb.mean()
    denom = float(np.linalg.norm(ga) * np.linalg.norm(gb))
    if denom < 1e-6:
        return 0.0
    return float((ga * gb).sum() / denom)


def window_difference(before: np.ndarray, ref: np.ndarray, after: np.ndarray) -> str:
    """两次窗口取帧夹住同一实例的设备截图。局部按钮不能被全图平均值掩盖。"""
    frames = (before, ref, after)
    if any(not isinstance(f, np.ndarray) or f.ndim != 3 or f.shape[2] != 3
           or f.dtype != np.uint8 or min(f.shape[:2]) <= 100 for f in frames):
        return "复核画面无效"
    if before.shape != ref.shape or after.shape != ref.shape:
        return "复核时画面尺寸不一致"
    if ref[::8, ::8].std() < 2:
        return "ADB 参考画面是纯色"
    if min(_frame_similarity(f, ref) for f in (before, after)) < .85:
        return "复核时窗口画面与设备不一致"
    diffs = [cv2.absdiff(f, ref) for f in (before, after)]
    mean = min(float(d.mean()) for d in diffs)
    if mean > 3.0:
        return f"窗口与 ADB 的平均色差 {mean:.1f} 超过 3.0"
    # 前后均与设备不同、且自身静止的像素更像旧内容。动态区域允许前后帧有时间差。
    a, b = (d[::4, ::4].max(axis=2) for d in diffs)
    steady = cv2.absdiff(before[::4, ::4], after[::4, ::4]).max(axis=2) < 16
    changed = float(((a > 48) & (b > 48) & steady).mean())
    if changed > .003:
        return f"窗口静止区域与 ADB 不符（{changed:.2%}）"
    return ""


def _compare_frames(take: Callable[[], np.ndarray | None], adb: Callable[[], np.ndarray],
                    ref: np.ndarray | None = None) -> tuple[str, float | None]:
    """ADB 传输比取图慢。只在选源时，在传输期间采样，找与设备同一时刻的窗口帧。"""
    first = take()
    if first is None:
        return "未获得窗口原帧", None
    candidates = [first]
    if ref is None:
        # 实测设备取图后还要约 150 ms 才能接收完，首 120 ms 的窗口图更接近取图时刻。
        # 窗口始终由同一线程在 DPI 保护下读取，后台仅发一条 ADB 只读请求。
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="adb-verify") as pool:
            job = pool.submit(adb)
            limit = time.monotonic() + .12
            while not job.done() and len(candidates) < 6 and time.monotonic() < limit:
                frame = take()
                if frame is None:
                    return "未获得窗口原帧", None
                candidates.append(frame)
            ref = job.result()
    if (not isinstance(ref, np.ndarray) or ref.ndim != 3 or ref.shape[2] != 3
            or min(ref.shape[:2]) <= 100 or ref.dtype != np.uint8 or ref[::8, ::8].std() < 2):
        return "ADB 参考画面无效", None
    last = take()
    if last is None:
        return "未获得窗口原帧", None
    if any(f.shape != ref.shape for f in (*candidates, last)):
        return "复核时画面尺寸不一致", None
    # 最相近帧用于对齐动画。再和最新帧交叉核对，拒绝中途切页或局部长期不变的旧图。
    best = min(candidates, key=lambda f: cv2.absdiff(f[::4, ::4], ref[::4, ::4]).mean())
    similarity = _frame_similarity(best, ref)
    if similarity < .85:
        return f"与 ADB 画面一致性 {similarity:.3f}，要求至少 0.850", similarity
    return window_difference(best, ref, last), similarity


def confirm_window(candidate: BlueStacksWindowGrabber, adb: Callable[[], np.ndarray]) -> str:
    """恢复时另取一组样本。禁用单帧 ADB 兜底，防止把设备帧误当成窗口原帧。"""
    issue, similarity = _compare_frames(lambda: candidate.grab(native_only=True), adb)
    if issue and similarity is not None:
        candidate.mismatch = True
    return issue


class BlueStacksWindowGrabber:
    """使用 Windows PrintWindow(PW_RENDERFULLCONTENT) 高速抓取蓝叠画面（~10-25ms）。

    启动时必须通过与 ADB 真实截图的画面一致性校验（相关系数 >= 0.85），确认没有抓错窗口、
    没有黑屏、没有标题栏/侧边栏偏移后才启用；运行中如果蓝叠被最小化或临时抓黑屏，自动单帧回退 ADB。
    """

    backend = "PrintWindow"

    def __init__(self, target_size: tuple[int, int], fallback: Callable[[], np.ndarray]):
        self.target_size = target_size if target_size[0] > 100 and target_size[1] > 100 else (1920, 1080)
        self.fallback = fallback
        self.hwnd: int | None = None
        self.top_hwnd: int | None = None
        self._dc: Any = None
        self._bmp: Any = None
        self._old: Any = None
        self._bits: Any = None
        self._buf_size: tuple[int, int] = (0, 0)
        self._lock = threading.Lock()
        self.similarity: float = 0.0
        self.issue = ""
        self.consecutive_fallbacks = 0
        self.mismatch = False

    def _free_gdi(self) -> None:
        if sys.platform != "win32":
            return
        if self._dc and self._old:
            try:
                _g32.SelectObject(self._dc, self._old)
            except Exception:
                pass
            self._old = None
        if self._bmp:
            try:
                _g32.DeleteObject(self._bmp)
            except Exception:
                pass
            self._bmp = None
        if self._dc:
            try:
                _g32.DeleteDC(self._dc)
            except Exception:
                pass
            self._dc = None
        self._bits = None
        self._buf_size = (0, 0)

    def _ensure_gdi(self, w: int, h: int) -> None:
        if self._dc and self._bmp and self._buf_size == (w, h):
            return
        self._free_gdi()
        dc = _g32.CreateCompatibleDC(None)
        if not dc:
            raise RuntimeError("CreateCompatibleDC 失败")
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # 负值表示自顶向下（无需上下翻转）
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits = ctypes.c_void_p()
        bmp = _g32.CreateDIBSection(dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not bmp or not bits.value:
            _g32.DeleteDC(dc)
            raise RuntimeError("CreateDIBSection 失败")
        old = _g32.SelectObject(dc, bmp)
        self._dc, self._bmp, self._old, self._bits, self._buf_size = dc, bmp, old, bits, (w, h)

    def _capture_once(self) -> np.ndarray | None:
        self.issue = ""
        if sys.platform != "win32":
            self.issue = "当前系统不支持窗口截图"
            return None
        if not self.hwnd or not win32.is_window(self.hwnd):
            # 多开或重启时，新窗口必须通过 probe 对照原 ADB 序列号，不能静默换到别的实例。
            self.issue = "已核实的蓝叠渲染窗口失效"
            return None
        if self.top_hwnd and win32.is_iconic(self.top_hwnd):
            self.issue = "蓝叠已最小化"
            return None
        area = win32.client_area(self.hwnd)
        if not area:
            self.issue = "无法读取蓝叠画面大小"
            return None
        w, h = area[2], area[3]
        if w < 640 or h < 360:
            self.issue = f"渲染窗口过小，当前 {w}×{h}"
            return None
        self._ensure_gdi(w, h)
        ctypes.set_last_error(0)
        ok = _u32.PrintWindow(self.hwnd, self._dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
        if not ok:
            first_error = ctypes.get_last_error()
            ctypes.set_last_error(0)
            ok = _u32.PrintWindow(self.hwnd, self._dc, PW_RENDERFULLCONTENT)
            if not ok:
                error = ctypes.get_last_error() or first_error
                self.issue = ("Windows 拒绝截图，错误 5。请从托盘退出蓝叠，再以普通权限启动蓝叠"
                              if error == 5 else f"PrintWindow 调用失败，Windows 错误 {error}")
                return None
        raw = ctypes.string_at(self._bits.value, w * h * 4)
        bgr = cv2.cvtColor(np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4), cv2.COLOR_BGRA2BGR)
        if float(bgr[::8, ::8].std()) < 2.0:
            self.issue = "抓到黑屏或纯色画面"
            return None
        tw, th = self.target_size
        if (w, h) != (tw, th):
            bgr = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_LINEAR)
        return bgr

    def _locate(self) -> tuple[int | None, int | None]:
        return find_render_window(self.target_size[0] / self.target_size[1])

    def probe(self, ref_img: np.ndarray | None = None) -> bool:
        """探测并对照 ADB 截图校验：确认画面内容与尺寸完全对齐才返回 True。"""
        self.issue = ""
        self.similarity = 0.0
        self.mismatch = False
        if sys.platform != "win32":
            self.issue = "当前系统不支持窗口截图"
            return False
        with _dpi_pixels(), self._lock:
            self.hwnd, self.top_hwnd = self._locate()
            if not self.hwnd:
                self.issue = "未找到可见渲染窗口，请确认蓝叠没有最小化"
                return False
            issue, similarity = _compare_frames(self._capture_once, self.fallback, ref_img)
            if issue and ref_img is None and similarity is not None and similarity >= .98:
                # 当前页有动画时允许再核对一次，保持相同的色差和局部变化门槛。
                issue, similarity = _compare_frames(self._capture_once, self.fallback)
            self.similarity = similarity or 0.0
            self.mismatch = bool(issue and similarity is not None)
            if issue:
                self.issue = self.issue or issue
                self._free_gdi()
            return not issue

    def grab(self, *, native_only: bool = False) -> np.ndarray:
        with _dpi_pixels(), self._lock:
            try:
                img = self._capture_once()
                if img is not None:
                    self.consecutive_fallbacks = 0
                    return img
            except Exception as exc:
                self.issue = type(exc).__name__
                self._free_gdi()
            self.consecutive_fallbacks += 1
        if native_only:
            raise RuntimeError(self.issue or "未获得窗口原帧")
        return self.fallback()

    def close(self) -> None:
        with self._lock:
            self._free_gdi()
