"""通用 ADB 触控后端：给蓝叠 / MuMu 之外的模拟器兜底用。

这条路只依赖 `adb shell input`：安卓 9 以后有 `input motionevent DOWN|MOVE|UP x y`，能表达
"按下 → 挪动 → 抬手"；老系统没有这个子命令，就退化成 `input swipe x1 y1 x2 y2 毫秒`，
一整下点击当成一次极短的滑动来发。

代价写在这里，省得以后有人问：每次触摸是一次 adb shell 往返（实测 100~300 ms），
比蓝叠的 evdev 写入（~1 ms）和 MuMu 的 IPC 慢一到两个数量级。它只适合"能跑就行"的场景，
挂机主力还是那两个专用后端。接口形状照着 nemu_ipc 的那份抄（touch_down / touch_up / disconnect），
所以 Device 那边不需要知道底下换了一条路。
"""
from __future__ import annotations

import time
from typing import Any

from longniang_pcr.ops.device.adb import Adb

MOTION_TIMEOUT = 10.0
MIN_SWIPE_MS = 60


class AdbTouch:
    """用 adb shell input 发触摸。没有 pinned（拿不到进程内的毫秒级时序），按普通路径点。"""

    touch_name = "ADB 输入（通用）"
    pinned = False

    def __init__(self, adb: Adb, size: tuple[int, int] = (0, 0), log: Any | None = None):
        self.adb = adb
        self.size = size
        self.log = log
        self.motionevent = True          # probe() 之后才知道准不准
        self._down = False
        self._x = 0
        self._y = 0
        self._t0 = 0.0

    # ---- 能力检测 ----
    def probe(self) -> bool:
        """试一条无副作用的 UP，看这台设备认不认 motionevent。"""
        out = self.adb.shell("input motionevent UP 1 1", MOTION_TIMEOUT)
        low = (out or "").lower()
        self.motionevent = not ("unknown" in low or "usage" in low or "error" in low)
        return self.motionevent

    # ---- 触摸 ----
    def touch_down(self, x: int, y: int) -> int:
        self._x, self._y = int(x), int(y)
        if not self._down:
            self._t0 = time.perf_counter()
        if self.motionevent:
            verb = "MOVE" if self._down else "DOWN"
            self.adb.shell(f"input motionevent {verb} {self._x} {self._y}", MOTION_TIMEOUT)
        self._down = True
        return 0

    def touch_up(self) -> int:
        if not self._down:
            return 0
        if self.motionevent:
            self.adb.shell(f"input motionevent UP {self._x} {self._y}", MOTION_TIMEOUT)
        else:
            held = int(max(MIN_SWIPE_MS, (time.perf_counter() - self._t0) * 1000.0))
            self.adb.shell(f"input swipe {self._x} {self._y} {self._x} {self._y} {held}", MOTION_TIMEOUT)
        self._down = False
        return 0

    # 没有 pinned 实现；Device.press 会因为 pinned=False 走普通路径，这两个只是占位
    def touch_down_pinned(self, x: int, y: int) -> int:
        return self.touch_down(x, y)

    def touch_up_pinned(self) -> int:
        return self.touch_up()

    def disconnect(self) -> None:
        """没有长连接要断，留个同名方法给 Device.close()。"""
