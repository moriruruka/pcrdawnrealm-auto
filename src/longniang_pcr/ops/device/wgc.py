"""仅捕获已定位的蓝叠 HWND。PrintWindow 返回旧帧时，换用 Windows Graphics Capture。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import threading
import time
from functools import cache
from typing import Any

import cv2
import numpy as np

from . import bluestacks as bs, win32


@cache
def _bounds_api():
    return ctypes.WinDLL("dwmapi").DwmGetWindowAttribute


def _region(hwnd: int, top: int, pid: int) -> tuple[int, int, int, int, int, int]:
    """用 DWM 可见边框定位游戏客户区，排除系统阴影、蓝叠侧边栏和标题栏。"""
    if (not pid or win32.window_pid(top) != pid or win32.window_pid(hwnd) != pid
            or win32.user32.GetAncestor(hwnd, win32.GA_ROOT) != top
            or win32.is_iconic(top) or not win32.user32.IsWindowVisible(hwnd)):
        raise RuntimeError("蓝叠窗口已变化或最小化")
    rect = wt.RECT()
    bounds = _bounds_api()
    # DWMWA_EXTENDED_FRAME_BOUNDS = 9，单位为物理像素。
    if bounds(wt.HWND(top), 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        raise RuntimeError("无法定位蓝叠窗口边界")
    area = win32.client_area(hwnd)
    if not area:
        raise RuntimeError("无法读取蓝叠客户区")
    left, up, w, h = area
    x, y = left - rect.left, up - rect.top
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if w < 640 or h < 360 or x < 0 or y < 0 or x+w > width or y+h > height:
        raise RuntimeError("蓝叠游戏区域越界")
    return width, height, x, y, w, h


class _Frames:
    """每次调用只收请求之后的新帧。没有请求时不把原生缓冲区复制到 Python。"""

    def __init__(self):
        self.cv = threading.Condition()
        self.closed = False
        self.request = 0
        self.last = 0
        self.image: np.ndarray | None = None

    def arrive(self, frame: Any, _control: Any) -> None:
        with self.cv:
            # WGC 的 SystemRelativeTime 与本机 CPython perf_counter 均来自 QPC，单位换为 100 ns。
            if (self.closed or not self.request or frame.timespan < self.request
                    or frame.timespan <= self.last):
                return
            self.request = 0
            self.last = frame.timespan
            self.image = frame.frame_buffer.copy()
            self.cv.notify_all()

    def end(self) -> None:
        with self.cv:
            self.closed = True
            self.image = None
            self.cv.notify_all()

    def read(self, timeout: float) -> np.ndarray | None:
        with self.cv:
            self.request = time.perf_counter_ns() // 100
            self.cv.wait_for(lambda: self.image is not None or self.closed, timeout)
            self.request = 0
            image, self.image = self.image, None
            return image


class WgcGrabber(bs.BlueStacksWindowGrabber):
    backend = "WGC"

    def __init__(self, primary: bs.BlueStacksWindowGrabber):
        super().__init__(primary.target_size, primary.fallback)
        self.hwnd, self.top_hwnd = primary.hwnd, primary.top_hwnd
        self._pid = 0
        self._frames = _Frames()
        self._control: Any = None
        self._capture: Any = None

    def _locate(self) -> tuple[int, int]:
        if not self.hwnd or not self.top_hwnd:
            raise RuntimeError("没有可复核的蓝叠窗口")
        # 不按标题搜，也不截整个显示器。实例有歧义时，继续使用原 ADB 序列号。
        players = {p["pid"] for p in bs.processes() if p["name"].lower().startswith("hd-player")}
        self._pid = win32.window_pid(self.top_hwnd)
        if players != {self._pid}:
            raise RuntimeError("无法唯一确认蓝叠实例")
        _region(self.hwnd, self.top_hwnd, self._pid)
        from windows_capture import WindowsCapture

        cap = WindowsCapture(window_hwnd=self.top_hwnd, cursor_capture=False)
        cap.frame_handler, cap.closed_handler = self._frames.arrive, self._frames.end
        self._capture = cap
        self._control = cap.start_free_threaded()
        return self.hwnd, self.top_hwnd

    def _capture_once(self) -> np.ndarray | None:
        self.issue = ""
        if not self.hwnd or not self.top_hwnd or self._control is None:
            self.issue = "WGC 未就绪"
            return None
        try:
            box = _region(self.hwnd, self.top_hwnd, self._pid)
            frame = self._frames.read(.12 if self._frames.last else 1.0)
            if frame is None:
                self.issue = "WGC 未收到新帧"
                return None
            width, height, x, y, w, h = box
            if (frame.shape != (height, width, 4)
                    or _region(self.hwnd, self.top_hwnd, self._pid) != box):
                self.issue = "WGC 捕获期间窗口尺寸变化"
                return None
            img = cv2.resize(frame[y:y+h, x:x+w], self.target_size, interpolation=cv2.INTER_LINEAR)
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            if img[::8, ::8].std() < 2:
                self.issue = "WGC 返回纯色画面"
                return None
            return img
        except (OSError, RuntimeError) as exc:
            self.issue = str(exc)
            return None

    def close(self) -> None:
        self._frames.end()
        control, self._control = self._control, None
        if control is not None:
            try:
                control.stop()
            except Exception:
                pass
        if self._capture is not None:
            # 解除原生对象持有的回调引用，避免多次重试积累窗口会话。
            self._capture.capture = None
            self._capture = None
