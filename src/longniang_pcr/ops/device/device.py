"""设备层：对上只暴露“截图”和“按下 / 移动 / 抬起”。

实测后定的路线：MuMu 自带接口截图（约 10 毫秒）+ MuMu 自带接口触摸（坐标就是屏幕坐标，
事件格式和鼠标点击一致）；ADB 截图只作兜底。没有 MuMu 接口就不发触摸——`adb input` 那种
“按下和抬起同时完成”的点法特征太明显，宁可不点。
"""
from __future__ import annotations

import time
from typing import Any, Protocol

import numpy as np

from longniang_pcr.ops.device import discover
from longniang_pcr.ops.device.nemu_ipc import call_with_timeout


UP_TRIES = 2                 # 抬手最多发几次（第一次没成功就补发）
UP_UNSURE = -3               # 送出去了、没等到回话（蓝叠触控里 shell 回话超时，见 bluestacks.BlueStacksTouch._send）


class DeviceError(RuntimeError):
    pass


class DeviceLike(Protocol):
    size: tuple[int, int]

    def screenshot(self) -> np.ndarray: ...
    def down(self, x: int, y: int) -> None: ...
    def move(self, x: int, y: int) -> None: ...
    def up(self) -> None: ...


class _Quiet:
    """discover 里的函数需要一个“报告”对象；正式运行时不需要那么啰嗦。"""

    def __init__(self, log: Any | None = None):
        self.log = log
        self.data: dict[str, Any] = {}

    def _w(self, text: str) -> None:
        if self.log is not None:
            self.log.say(text)

    def say(self, text: str = "") -> None: self._w(text)
    def head(self, text: str) -> None: pass
    def info(self, text: str) -> None: pass
    def ok(self, text: str) -> None: pass
    def warn(self, text: str) -> None: self._w("  ! " + text)
    def bad(self, text: str) -> None: self._w("  × " + text)
    def put(self, key: str, value: Any) -> None: self.data[key] = value


class Device:
    def __init__(self, target: discover.Target, nemu: Any | None, grabber: discover.Grabber):
        self.target = target
        self.nemu = nemu
        self.grabber = grabber
        self.size: tuple[int, int] = (0, 0)
        self._pressed = False
        self._fail = 0
        self.last_down: Any = None                 # 最近一次按下，接口的返回值（0 = 成功）
        self.last_up: list[Any] = []               # 最近一次抬手，每次发送的返回值；发了两次说明第一次没成功、补发过
        self.up_failed = 0                         # 补发以后还是没成功的次数
        self.up_unsure = 0                         # 抬手送出去了、但没等到 shell 回话的次数（设备忙的时候回话会慢十几秒）

    # ---- 连接 ----
    @classmethod
    def open(cls, log: Any | None = None) -> "Device":
        rep = _Quiet(log)
        try:
            t = discover.find_target(rep)
        except discover.DiscoverError as e:
            raise DeviceError(str(e)) from e
        nemu = discover.open_nemu(t, rep)
        grab = discover.Grabber(t, nemu)
        if not grab.pick(rep):
            raise DeviceError("截不到模拟器的画面（MuMu 接口和 ADB 都试过了）。先跑一次“连接测试”看看哪里不对。")
        dev = cls(t, nemu, grab)
        img = dev.screenshot()
        dev.size = (img.shape[1], img.shape[0])
        if hasattr(nemu, "size"):
            nemu.size = dev.size
        return dev

    @property
    def can_touch(self) -> bool:
        return self.nemu is not None

    def describe(self) -> dict[str, Any]:
        touch_name = getattr(self.nemu, "touch_name", "MuMu 接口") if self.can_touch else "无"
        return {"serial": self.target.serial, "index": self.target.index, "android": self.target.android,
                "size": list(self.size), "screenshot": self.grabber.name,
                "touch": touch_name, "game": self.target.game,
                "window_issue": getattr(self.grabber, "window_issue", ""),
                "window_backend": getattr(self.grabber, "window_backend", "")}

    # ---- 截图 ----
    def screenshot(self) -> np.ndarray:
        last: Exception | None = None
        for attempt in range(3):
            try:
                if self.grabber.name == "MuMu 接口":
                    img = call_with_timeout(self.grabber.grab, 5.0)
                else:
                    img = self.grabber.grab()
                if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
                    self._fail = 0
                    return img
                last = DeviceError("截图是空的")
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(0.2 * (attempt + 1))
        self._fail += 1
        if self.grabber.name == "MuMu 接口" and self._fail >= 2:
            self.grabber.nemu = None                      # MuMu 接口连续失败：退到 ADB 截图
            if self.grabber.pick(None):
                return self.grabber.grab()
        raise DeviceError(f"截图失败：{type(last).__name__}: {last}")

    # ---- 截图：换一条路（窗口截图卡住不动的时候用）----
    def _adb_capture(self) -> Any:
        """ADB 直取一帧（原始流比 PNG 快约 45 ms）；没有原始流才用 PNG。"""
        if str(self.grabber.name).startswith("ADB PNG") or getattr(self.grabber, "adb_source", None) == self.target.adb.screencap_png:
            return self.target.adb.screencap_png
        raw = getattr(self.target.adb, "screencap_raw", None)
        return raw if raw is not None else self.target.adb.screencap_png

    def screenshot_alt(self) -> np.ndarray:
        """不走窗口截图，直接从 ADB 取一张（实测原始流约 0.17 秒、PNG 约 0.22 秒）。"""
        img = self._adb_capture()()
        if not (isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100):
            raise DeviceError("ADB 截图是空的")
        return img

    def use_alt_capture(self) -> bool:
        """以后都从 ADB 截图（窗口截图返回的是卡住的旧画面）。返回 True = 换过了。"""
        if str(getattr(self.grabber, "name", "")).startswith("ADB"):
            return False
        fn = self._adb_capture()
        self.grabber._fn = fn
        self.grabber.name = "ADB 原始流（窗口截图卡住了，换过来的）" if fn != self.target.adb.screencap_png else "ADB PNG（窗口截图卡住了，换过来的）"
        if getattr(self.grabber, "window_backend", "") == "WGC":
            self.grabber.close()
        self.grabber.window_backend = ""
        return True

    def try_window_capture(self) -> str:
        """试着换回窗口截图（比 ADB 快十倍）：重新挑一次，拿窗口画面和 ADB 画面比一比，像才用它。返回现在用的方式。"""
        try:
            if self.target.kind == "bluestacks":
                self.grabber.pick(None, window_only=True)
                return self.grabber.name
            if not self.grabber.pick(None):
                return self.grabber.name
            if str(self.grabber.name).startswith("ADB"):
                return self.grabber.name
            win = self.grabber.grab()
            adb = self.screenshot_alt()
            issue = getattr(getattr(self.grabber, "_win_grabber", None), "issue", "")
            if isinstance(issue, str) and issue:
                self.grabber.window_issue = issue
                self.use_alt_capture()
                return self.grabber.name
            if win is None or adb is None or win.shape != adb.shape:
                self.grabber.window_issue = "复核时两张图尺寸不一致"
                self.use_alt_capture()
                return self.grabber.name
            diff = float(np.abs(win.astype(np.int16) - adb.astype(np.int16)).mean())
            if diff > 3.0:                              # 窗口还是旧画面：退回 ADB
                self.grabber.window_issue = f"复核时窗口与 ADB 的平均色差 {diff:.1f} 超过 3.0"
                self.use_alt_capture()
        except Exception as exc:  # noqa: BLE001 —— 换不回来就用 ADB 接着跑
            self.grabber.window_issue = type(exc).__name__
            self.use_alt_capture()
        return self.grabber.name

    # ---- 触摸 ----
    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        w, h = self.size
        return int(min(max(round(x), 1), w - 2)), int(min(max(round(y), 1), h - 2))

    def down(self, x: float, y: float) -> None:
        if self.nemu is None:
            raise DeviceError("MuMu 触摸接口没连上，不发触摸。")
        xi, yi = self._clamp(x, y)
        self.last_down = self.nemu.touch_down(xi, yi)
        self._pressed = True

    def move(self, x: float, y: float) -> None:
        if self.nemu is None or not self._pressed:
            return
        xi, yi = self._clamp(x, y)
        self.nemu.touch_down(xi, yi)                      # 按住时再发一次 touch_down 就是移动（实测）

    def up(self) -> None:
        """抬手。接口说没成功（返回值不是 0，或者调用出错）就补发一次；每次发送的结果记在 last_up 里，运行器会写进日志。
        抬手没送进游戏时，游戏会把这一下当成长按（弹出角色详情、拖动名单）。"""
        codes: list[Any] = []
        if self.nemu is not None and self._pressed:
            for _ in range(UP_TRIES):
                codes.append(self._send_up())
                if codes[-1] in (0, UP_UNSURE):      # UP_UNSURE：没等到回话，事件已经写进设备了，不再补发（补发也只是再等一次）
                    break
            if codes[-1] == UP_UNSURE:
                self.up_unsure += 1
            elif codes[-1] != 0:
                self.up_failed += 1
        self._pressed = False
        self.last_up = codes

    def _send_up(self) -> Any:
        try:
            return int(self.nemu.touch_up())
        except Exception as e:  # noqa: BLE001 —— 记下来由 up() 补发，不在这里中断
            return f"{type(e).__name__}: {e}"

    def release(self) -> list[Any]:
        """补发一次抬手：不管记的是不是已经抬起来了，都再发一次（游戏可能没收到刚才那一下的抬手，还当按着）。
        没按着的时候发过去，游戏什么也不做。返回每次发送的结果（同 up()，运行器会写进日志）。"""
        codes: list[Any] = []
        if self.nemu is not None:
            for _ in range(UP_TRIES):
                codes.append(self._send_up())
                if codes[-1] in (0, UP_UNSURE):
                    break
            if codes[-1] == UP_UNSURE:
                self.up_unsure += 1
            elif codes[-1] != 0:
                self.up_failed += 1
        self._pressed = False
        self.last_up = codes
        return codes

    def press(self, x: float, y: float, ms: float, moves: list[tuple[float, float, float]], waiter: Any) -> float | None:
        """一整下点击：按下 → 按计划挪几下（moves：[(按下后第几毫秒, x, y)]）→ 按满 ms 毫秒抬手。
        按下到抬手这一段一直拿着 GIL（触摸函数用 PyDLL 绑的那一份、等待用 waiter.until），别的线程插不进来，抬手不会被拖晚。
        返回实际按住的毫秒数；这台电脑用不了这种办法（触摸接口没绑上 PyDLL、计时器用不了）返回 None，由调用方照原来的办法点。
        调用方负责：进来之前把线程切换间隔调大、先 flush（见 human.Human.tap）。"""
        if self.nemu is None:
            raise DeviceError("MuMu 触摸接口没连上，不发触摸。")
        if not getattr(self.nemu, "pinned", False) or waiter is None or not getattr(waiter, "ok", False):
            return None
        xi, yi = self._clamp(x, y)
        pts = [(float(t),) + self._clamp(mx, my) for t, mx, my in moves]
        down, up_codes = self.nemu.touch_down_pinned, []
        self._pressed = True
        t0 = time.perf_counter()
        try:
            self.last_down = down(xi, yi)
            t0 = time.perf_counter()
            for t, mx, my in pts:
                waiter.until(t0 + t / 1000.0)
                down(mx, my)                          # 按住时再发一次 touch_down 就是移动
            waiter.until(t0 + ms / 1000.0)
        finally:
            for _ in range(UP_TRIES):                 # 抬手：没成功就补发（同 up()）
                try:
                    up_codes.append(int(self.nemu.touch_up_pinned()))
                except Exception as e:  # noqa: BLE001
                    up_codes.append(f"{type(e).__name__}: {e}")
                if up_codes[-1] in (0, UP_UNSURE):
                    break
            held = (time.perf_counter() - t0) * 1000.0
            if up_codes[-1] == UP_UNSURE:
                self.up_unsure += 1
            elif up_codes[-1] != 0:
                self.up_failed += 1
            self._pressed = False
            self.last_up = up_codes
        return held

    def back(self) -> bool:
        """按一次安卓「返回」键（KEYCODE_BACK）。认不出画面的时候用它退回上一层：比乱点安全，也不会点到付费按钮。
        走 ADB 的 input，不碰那块 evdev 触摸通道（那条通道是长连接，插别的命令怕搅乱）。"""
        try:
            self.target.adb.shell("input keyevent 4", 10.0)
            return True
        except Exception as e:  # noqa: BLE001 —— 按不动就当没这一步，恢复流程照旧的写法继续
            self.last_up = [f"back: {type(e).__name__}: {e}"]
            return False

    # ---- 游戏还在不在前台（闪退恢复用）：只问系统“现在最前面是哪个应用”、启动游戏，不碰游戏本身 ----
    def foreground(self) -> str | None:
        """现在在最前面的应用的包名（用 ADB 问安卓系统）。问不到返回 None。"""
        import re
        try:
            out = self.target.adb.shell("dumpsys activity activities | grep -E 'ResumedActivity'", 8.0)
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r"\s([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/", out or "")
        return m.group(1) if m else None

    def launch_game(self, restart: bool = False) -> bool:
        """启动游戏（和在桌面上点一下图标一样）。restart = 先把它彻底关掉再开（卡死时用）。发出去了返回 True。"""
        pkg = self.target.game
        if not pkg:
            return False
        try:
            if restart:
                self.target.adb.shell(f"am force-stop {pkg}", 10.0)
                time.sleep(1.0)
            self.target.adb.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", 15.0)
            return True
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        try:
            self.up()
        finally:
            if hasattr(self.grabber, "close"):
                try:
                    self.grabber.close()
                except Exception:  # noqa: BLE001
                    pass
            if self.nemu is not None:
                try:
                    self.nemu.disconnect()
                except Exception:  # noqa: BLE001
                    pass
