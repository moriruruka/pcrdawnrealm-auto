"""运行器：看一眼 → 认页面 → （单步模式下问你）→ 拟人点击 → 记日志。

守住几条线：
- 认不出的画面不动手，等一会儿还认不出就把最近几帧存下来、请你在模拟器里手动点过去（工具自己还是不碰），
  认出下一个画面以后接着跑；等到上限还没人管才停（用户定的；Limits.unknown_wait = 0 时和以前一样直接停）；
- 单步模式下每一下点击都先告诉你要点哪里，等你回车；你确认之后还会再看一眼画面，变了就不点；
- 有步数和时间上限；随时可以按停止键；
- 自动跑的时候你自己动手点了模拟器：先停手，等你停够一会儿再重新看画面接着来（hands.py）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from longniang_pcr.ops.human import LATE_MS, Human
from longniang_pcr.ui.runlog import RunLog
from longniang_pcr.ops.stop import StopFlag, Stopped
from longniang_pcr.ops.vision.pages import NORM_H, NORM_W, PageBook, PageResult

NBox = tuple[float, float, float, float]         # 1280×720 坐标的 x, y, w, h


class Halt(Exception):
    """拿不准，停下来交给人。"""


@dataclass
class Limits:
    max_taps: int = 60
    max_seconds: float = 600.0
    unknown_timeout: float = 20.0                # 认不出的画面等这么久以后，请你来点（unknown_wait = 0 时到这里就停）
    unknown_wait: float = 0.0                    # 请你来点以后最多再等多少秒；到了还认不出就停。0 = 不等（tools/walk.py 按设置给，默认 1800）
    wait_timeout: float = 90.0                   # 加载、数据连接这类等待最多这么久
    poll: float = 0.22
    settle: float = 0.25                         # 一个页面至少连续出现这么久才算数
    settle_pages: dict[str, float] = field(default_factory=lambda: {"map": 1.2})
    # ↑ 地图要多等一会儿：对话框弹出来之前，地图会先露出来将近 1 秒（演练里实测）


REACT_FLOOR = 0.12           # 画面早就看到了、想的时间也够了：点之前最少还是留这么一小下
RE_LOOK_MIN = 0.45           # 这一眼到现在不到这么久（刚看过）：点之前不再多截一张
PRE_MAX_AGE = 0.9            # 提前抓的那张图放这么久还算新鲜（ADB 抓屏 0.17 秒、点完歇 0.22 秒，一般 0.4 秒内）
CAP_SLOW_MAX = 2             # 预取连着这么多次都超时：认定截图后端卡住，改走 ADB 抓（不然主线程会堵在截图锁上）


@dataclass
class Seen:
    img: np.ndarray
    res: PageResult
    t: float = field(default_factory=time.time)      # 这一眼是什么时候看的（点之前“反应 / 想一想”的时间从这一刻算起）
    ms: float = 0.0                                  # 这一眼花了多少毫秒（截图 + 认页面）：查“每一步都慢一点”用

    @property
    def page(self) -> str:
        return self.res.page


def _default_ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return "q"


class Runner:
    _window_recheck = False                      # 局部不一致，下一眼必须再次和 ADB 对照
    _window_invalid_before = 0.0                  # 在此之前按旧画面算出的操作要作废

    def __init__(self, dev: Any, book: PageBook, human: Human, log: RunLog, stop: StopFlag,
                 step_mode: bool = True, limits: Limits | None = None,
                 ask: Callable[[str], str] | None = None):
        self.dev, self.book, self.human, self.log, self.stop = dev, book, human, log, stop
        self.step_mode = step_mode
        self.limits = limits or Limits()
        self.ask = ask or _default_ask
        self.t0 = time.time()
        self.taps = 0
        self.step_no = 0
        self.recovery: Any = None                    # 挂机恢复（afk.Recovery）：认不出的画面先让它看一眼；没挂就和以前一样
        self.hands: Any = None                       # 你手动操作模拟器时先让一让（hands.Hands）；没挂就和以前一样
        self.helper: Any = None                      # 认不出的画面等过时限以后先问它（只在开发用的电脑上有，见 tools/dev/claude_help.py）
        self.hands_poll = 0.5
        self.settled: str | None = None              # 流程刚自己等过这个页面稳定（见 observe）：下一次看到它不用再多看一眼
        self.hand_asks: list[float] = []             # 认不出画面、请你手动点过去的那几次：每次等了多少秒（流程靠它知道“画面被你动过”）
        self.last_page, self.known_at = "", 0.0      # 最后认出的页面、什么时候认出的（认不出的画面照通用办法点之前看：还在不在战斗里、点了以后有没有认出过页面）
        self.press_held: list[float] = []            # 每一下实际按了多久（毫秒）：运行结束时报「抬手晚了」几次（查点击被当成长按用）
        self.press_pinned = 0                        # 其中按下到抬手整段拿着 GIL 点的几下（ops/pinned.py）
        self.on_ask: Callable[[str], None] | None = None     # 请你来点的那一刻叫一声（右下角通知）；没挂就只写在记录里
        self.alt_at = 0.0                            # 换到 ADB 截图的时间（0 = 没换过）；见 Device.use_alt_capture
        self.alt_try = 0.0                           # 上次试着换回窗口截图的时间
        self._retry_window_after = 30.0
        if (getattr(getattr(dev, "target", None), "kind", "") == "bluestacks"
                and str(getattr(getattr(dev, "grabber", None), "name", "")).startswith("ADB")):
            # 启动时就回退也要安排复核，避免整个任务一直用慢速截图。
            self.alt_at = self.alt_try = time.time()
            self.log.say("      蓝叠当前使用 ADB 截图。会在步骤之间复核窗口画面，一致后自动切换。")
        self.alt_rescues = 0                         # 「窗口截图卡住」这条兜底用过几次（最多 3 次）
        self._pre: tuple[np.ndarray, float] | None = None    # 停手的时候顺手先抓的一张（抓屏 0.17 秒，别让它挡在下一步前面）
        self._pre_thread: threading.Thread | None = None
        self._pre_lock = threading.Lock()
        self._pre_gen = 0                            # 预取编号：点过 / 换过后端 / 超时都要换一个，晚到的线程就写不进来
        self._shot_lock = threading.Lock()           # 截图后端不是并发安全的：主线程和预取线程排队进
        self.pre_err = 0                             # 预取失败了几次（以前裸吞异常，命中率恒 0 也看不出来）
        self.pre_slow = 0                            # 预取超时几次（截图后端可能卡住：连着几次就改用 ADB 抓）
        self._window_frame = b""
        self._window_since = self._window_tap = 0.0
        self.alt_shots = 0                           # 因为预取超时改走 ADB 抓的次数
        self._pre_stuck = False                      # 预取线程卡死在截图里了：以后不再 join、也别再抢那把锁
        self.pre_used = 0                            # 直接用了提前抓的那张几次（查提速有没有生效）
        self._tap_at = 0.0                           # 上一次点下去的时刻：比它早抓的图一律不用（那是点之前的画面，认出来的页面是错的）

    # ---- 上限 ----
    def _check_limits(self) -> None:
        self.stop.check()
        if time.time() - self.t0 > self.limits.max_seconds:
            raise Halt(f"到时间上限了（{self.limits.max_seconds:.0f} 秒）")
        if self.taps >= self.limits.max_taps:
            raise Halt(f"到点击次数上限了（{self.limits.max_taps} 次）")

    def check(self) -> None:
        """流程里自己轮询画面时调用：检查停止键和上限。"""
        self._check_limits()

    def yield_to_hands(self, page: str = "") -> bool:
        """你在手动操作模拟器：等到你停手够久再接着。等过返回 True——调用的地方必须重新看画面，不能照着之前看到的去点。
        单步模式不管这个：每一下本来就要你点头。"""
        h = self.hands
        if h is None or self.step_mode or not h.busy():
            return False
        t = last = time.time()
        self.log.say(f"      你在操作模拟器，我先不动；你停手 {h.quiet:.0f} 秒以后我重新看画面接着来。（停止键照常能用）")
        self.log.event("hands", what="wait", page=page)
        while h.busy():
            self.stop.check()
            self.stop.sleep(self.hands_poll)
            if time.time() - last >= 120:
                last = time.time()
                self.log.say(f"      …还在等你停手（已经让了 {last - t:.0f} 秒）")
        waited = time.time() - t
        self.t0 += waited                            # 让你的这段时间不算进时间上限
        h.waits.append(round(waited, 1))
        self.log.event("hands", what="resume", page=page, waited=round(waited, 1))
        self.log.say(f"      你停手了（让了 {waited:.0f} 秒），我重新看一下画面。")
        return True

    def _own_touch(self, on: bool) -> None:
        """告诉“盯着你动手”的那一位：这一下是工具自己点的，别算到你头上。"""
        h = self.hands
        if h is not None and hasattr(h, "own"):
            try:
                h.own(on)
            except Exception:  # noqa: BLE001
                pass

    def to_device(self, box: NBox) -> tuple[float, float, float, float]:
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        return box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy

    # ---- 看 ----
    def _shot_at(self) -> tuple[np.ndarray, float]:
        """抓一眼，连「开始抓」的时刻一起记下（和预取线程共用一把锁：截图后端不是并发安全的）。
        时刻要记在锁里面、紧贴 screenshot() 之前：锁外面那一段不算「这一张是什么时候的画面」。"""
        with self._shot_lock:
            at = time.monotonic()
            return self.dev.screenshot(), at

    def _shot(self) -> np.ndarray:
        return self._shot_at()[0]

    def _drop_prefetch(self) -> None:
        """手里那张提前抓的图作废（点过、换过后端、或者看出来是旧画面）：连编号一起换掉，晚到的线程写不进来。"""
        with self._pre_lock:
            self._pre = None
            self._pre_gen += 1

    def _start_prefetch(self) -> None:
        """停手等着的时候先把下一张图抓上来（截图是这一步唯一能提前做的事）。"""
        th = self._pre_thread
        if th is not None and th.is_alive():
            return
        with self._pre_lock:
            pre = self._pre
            if pre is not None:
                at = pre[1]
                if time.monotonic() - at <= PRE_MAX_AGE and at > self._tap_at:
                    return                       # 手里已经有一张新鲜的：别再抓（评审 astra：废图会堵住新预取）
                self._pre = None
            gen = self._pre_gen

        def grab() -> None:
            try:
                img, at = self._shot_at()        # 「开始抓」的时刻：点之前开始、点之后才返回的图就不算新图（评审 astra / neon）
            except Exception:  # noqa: BLE001 —— 抓不到就退回普通路径
                with self._pre_lock:
                    self.pre_err += 1
                    n = self.pre_err
                if n == 1:
                    self.log.say("      提前抓图这次没成（不要紧，用到的时候再抓一眼）。")
                return
            with self._pre_lock:
                if gen == self._pre_gen and self._pre is None:
                    self._pre = (img, at)

        self._pre_thread = threading.Thread(target=grab, name="prefetch", daemon=True)
        self._pre_thread.start()

    def _take_prefetch(self) -> np.ndarray | None:
        th = self._pre_thread
        if th is not None and th.is_alive():
            if not self._pre_stuck:
                th.join(timeout=0.4)
            if th.is_alive():
                # 这一眼超过 0.4 秒还没抓到：不再等它，连编号一起作废（评审 astra：只加编号不清图，
                # 它可能刚写进来，主线程再取就取到了作废的那张）。它可能是卡死在截图锁上了：
                # 记下来，以后不再 join（不然每眼白等 0.4 秒），也绝不就地再抓一眼（会堵在同一把锁上，评审 neon）
                self._pre_stuck = True
                self.pre_slow += 1
                self._drop_prefetch()
                return None
        self._pre_thread = None
        self._pre_stuck = False
        with self._pre_lock:
            pre, self._pre = self._pre, None
        if pre is None:
            return None
        img, at = pre
        if time.monotonic() - at > PRE_MAX_AGE or at <= self._tap_at:
            return None                              # 太旧，或者是点之前抓的（那时画面还没变）：老老实实重抓一眼
        self.pre_slow = 0                            # 这一眼好用：把「截图后端可能卡住」的计数清掉
        return img

    def verify_window(self, img: np.ndarray) -> bool:
        """换人后仍看不清时核对截图。切换了截图源就丢弃旧画面，回主循环重新识别。"""
        self.check()
        before = self.alt_at
        self._fresh_window(img, force=True)
        return self.alt_at != before

    def _window_unavailable(self) -> None:
        """运行中刚回退，给别的高速来源一次快速复查的机会。"""
        self.alt_at = self.alt_try = time.time()
        self._window_invalid_before = self.alt_at
        self._retry_window_after = 2.0
        self._window_frame = b""
        self._window_recheck = False
        self.pre_slow = 0

    def _fresh_window(self, img: np.ndarray, *, force: bool = False) -> np.ndarray:
        """窗口截图有时很快就返回旧帧，预取超时检测发现不了。点击后同帧先取 ADB 真值。"""
        grabber = getattr(self.dev, "grabber", None)
        if getattr(grabber, "name", "") != "蓝叠窗口截图":
            self._window_frame = b""
            self._window_recheck = False
            return img
        window = getattr(grabber, "_win_grabber", None)
        misses = getattr(window, "consecutive_fallbacks", 0)
        if isinstance(misses, int) and misses >= 2:
            # 目前读到的是同一实例的 ADB 帧。正式切换后，地图也能采用慢截图的走法。
            if self.dev.use_alt_capture():
                self._drop_prefetch()
                self._window_unavailable()
                grabber.window_issue = window.issue
                self.log.say(f"      蓝叠多次未能截取窗口（{window.issue}），先用 ADB。")
                self.log.event("capture_alt", what="window_unavailable", reason=window.issue)
            return img
        if not force and self._window_recheck and misses == 1:
            return img                          # 这一张是单帧回退的 ADB 图，不能拿来证明窗口已追上
        now = time.monotonic()
        sample = img[::12, ::12].tobytes()
        probe = force or self._window_recheck
        if not probe and self._window_frame != sample:
            self._window_frame = sample
            self._window_since, self._window_tap = now, self._tap_at
            return img
        acted = self._tap_at > self._window_tap
        if not probe and now - self._window_since < (0.85 if acted else 5.0):
            return img
        self._drop_prefetch()
        try:
            alt = self.dev.screenshot_alt()
        except Exception as exc:
            self.log.event("capture_alt", what="probe_failed", reason=str(exc))
            raise Halt("蓝叠画面停滞，ADB 截图也无法核对，已停止操作。") from exc
        if alt.shape != img.shape or alt[::12, ::12].std() < 2:
            raise Halt("ADB 截图尺寸异常或黑屏，已停止操作。")
        self.alt_shots += 1
        # 同一页面换了一名成员也要能发现。将局部变化与缩放、抗锯齿噪声区分开。
        delta = np.abs(img[::4, ::4].astype(np.int16) - alt[::4, ::4])
        changed = float((delta.max(axis=2) > 48).mean())
        if changed > 0.003:
            # 一次局部差异可能是两次取图之间出现了按钮反馈。现在就用设备画面，
            # 下一眼无论窗口有没有变化都再核一次，不能按旧图继续操作。
            if not probe and changed < 0.01:
                self._window_invalid_before = time.time()
                self._window_recheck = True
                self.log.event("window_lag", changed=round(changed, 5), acted=acted)
                return alt
            if not self.dev.use_alt_capture():
                raise Halt("窗口截图与设备画面不一致，无法切换截图方式。")
            self._window_unavailable()
            self.log.say("      蓝叠窗口画面停滞，已改用 ADB 截图。")
            self.log.event("capture_alt", what="stale_window", changed=round(changed, 5), acted=acted)
        else:
            if self._window_recheck:
                self._window_invalid_before = time.time()  # 复核期间同一页里的按钮也可能已变
            self._window_recheck = False
            self._window_frame = sample
            self._window_since, self._window_tap = now, self._tap_at
        return alt

    def _restore_capture(self) -> None:
        """只在流程步骤之间试探。若预取仍在读、战斗进行中或窗口不可用，继续沿用设备画面。"""
        if (not self.alt_at or time.time() - self.alt_try < self._retry_window_after
                or self.last_page == "battle" or self._pre_stuck
                or not self._shot_lock.acquire(blocking=False)):
            return
        try:
            self.alt_try = time.time()
            self._drop_prefetch()
            name = self.dev.try_window_capture()
            backend = getattr(self.dev.grabber, "window_backend", "")
            self.log.event("capture_alt", what="restore", name=name, backend=backend,
                           reason=getattr(self.dev.grabber, "window_issue", ""))
            if str(name).startswith("ADB"):
                self._retry_window_after = min(120.0, max(30.0, self._retry_window_after * 2))
            else:
                self.alt_at = 0.0
                self.pre_slow = 0
                self._retry_window_after = 30.0
                self._window_frame = b""
                self._window_recheck = False
                self.log.say(f"      窗口截图恢复正常了（{backend or name}），换回来。")
        finally:
            self._shot_lock.release()

    def look(self) -> Seen:
        t0 = time.time()
        direct_adb = False
        img = self._take_prefetch()
        if img is None:
            # 截图后端可能整个卡住并一直占着 _shot_lock（那就谁也抓不出来，主线程会在这里无限等）：
            # 预取线程还在跑 / 锁被占着 / 刚才连着几次没抓出来 —— 这一眼改走 ADB（它自己带超时）。
            busy = self._pre_stuck or self._shot_lock.locked() or (
                self._pre_thread is not None and self._pre_thread.is_alive())
            if (busy or self.pre_slow >= CAP_SLOW_MAX) and hasattr(self.dev, "screenshot_alt"):
                try:
                    img = self.dev.screenshot_alt()      # 走 adb，不碰窗口截图那把锁
                    direct_adb = True
                    self.alt_shots += 1
                except Exception:  # noqa: BLE001
                    if busy:
                        raise                            # 锁被占着时绝不回退去抢锁（会一起卡死，评审 neon）
                    img = self._shot()
            else:
                img = self._shot()
        else:
            self.pre_used += 1
        if not direct_adb:
            img = self._fresh_window(img)
        elif self._shot_lock.acquire(blocking=False):
            try:
                # 慢预取已结束。连续失败仍应转入正式回退，不能拿这张 ADB 帧当作窗口恢复。
                self.pre_slow = 0
                window = getattr(getattr(self.dev, "grabber", None), "_win_grabber", None)
                misses = getattr(window, "consecutive_fallbacks", 0)
                if isinstance(misses, int) and misses >= 2:
                    self._fresh_window(img)
            finally:
                self._shot_lock.release()
        self.log.keep(img)
        seen = Seen(img, self.book.recognize(img), ms=(time.time() - t0) * 1000)
        return seen

    def look_alt(self) -> Seen:
        """换一条路看一眼（ADB 截图）：窗口截图给的是卡住的旧画面时，用它核对现在到底是什么页面。"""
        t0 = time.time()
        img = self.dev.screenshot_alt()  # ADB 独立取帧，不等窗口锁
        self.log.keep(img)
        return Seen(img, self.book.recognize(img), ms=(time.time() - t0) * 1000)

    def observe(self, quiet: bool = False) -> Seen:
        """等到出现一个认识的、可以操作的页面（连续两次看到同一个页面才算数）。

        认不出的画面：先等 unknown_timeout 秒（过场、动画常常几秒就过去；换日、连接出错这类挂机恢复认得的会自己处理）。
        还认不出就请你在模拟器里手动点过去——工具不碰这个画面，只是接着看；认出下一个画面就接着跑。
        等你的这段时间不算进时间上限；最多等 unknown_wait 秒，到了还认不出才停。"""
        self._check_limits()
        self._restore_capture()
        start = time.time()
        unknown_since: float | None = None
        prev: Seen | None = None
        since = 0.0                                  # prev 这个页面是从什么时候开始连续出现的
        last_note = ""
        ask_since: float | None = None               # 从什么时候开始在等你手动点（None = 没在等）
        ask_tick = ask_said = 0.0
        looks = 0                                    # 这一轮 observe 看了几眼（记在 see 事件里，查“每一步都多看几眼”）
        while True:
            self._check_limits()
            if self.yield_to_hands():                # 你在自己点：这段时间不算“认不出来”，也不让挂机恢复去碰
                self.settled = None
                unknown_since, prev, start = None, None, time.time()
                ask_tick = time.time()               # 让手的那段 yield_to_hands 已经从时间上限里扣过了
                continue
            s = self.look()
            looks += 1
            now = time.time()
            if ask_since is not None:                # 等你的这段时间不算进时间上限
                self.t0 += max(0.0, now - ask_tick)
                ask_tick = now
            settled, self.settled = self.settled, None       # “已经等稳了”只管紧接着的这一眼
            if not s.res.known:
                unknown_since = unknown_since or now
                if self.recovery is not None and self.recovery.try_fix(s, now - unknown_since):
                    # 换日、连接出错、标题画面这类：它认得，已经点了一下。重新计时，接着看
                    unknown_since, prev, start = None, None, time.time()
                    continue
                if ask_since is not None:
                    if now - ask_since > self.limits.unknown_wait:
                        self.log.event("halt", why="unknown", note=s.res.note, asked=round(now - ask_since, 1))
                        raise Halt(f"这个画面我认不出来（{s.res.name}{'，' + s.res.note if s.res.note else ''}），"
                                   f"请你手动点过去以后又等了 {self.limits.unknown_wait / 60:.0f} 分钟，还是没等到认识的画面")
                    if now - ask_said >= 300.0:
                        ask_said = now
                        self.log.say(f"      …还在等你把这个画面点过去（已经等了 {(now - ask_since) / 60:.0f} 分钟）")
                elif now - unknown_since > self.limits.unknown_timeout:
                    if self.helper is not None and self.helper.try_help(s):      # 只在开发用的电脑上：先让帮手看一眼（见 tools/dev）
                        unknown_since, prev, start = None, None, time.time()
                        continue
                    files = self.log.dump_recent("unknown")
                    if self.limits.unknown_wait <= 0:
                        self.log.event("halt", why="unknown", note=s.res.note, shots=files)
                        raise Halt(f"这个画面我认不出来（{s.res.name}{'，' + s.res.note if s.res.note else ''}），"
                                   f"等了 {self.limits.unknown_timeout:.0f} 秒还是不认识")
                    ask_since = ask_tick = ask_said = now
                    what = f"{s.res.name}{'，' + s.res.note if s.res.note else ''}"
                    self.log.say(f"  ※ 这个画面我认不出来（{what}），已经等了 {self.limits.unknown_timeout:.0f} 秒。")      # 不用“!”开头：界面把那种行当成“怎么结束的”
                    self.log.say(f"    请你在模拟器里手动点过去——我不碰这个画面，认出下一个画面以后自己接着跑。"
                                 f"（最多等 {self.limits.unknown_wait / 60:.0f} 分钟；停止键照常能用；这几张截图已经存下来了）")
                    self.log.event("ask_hand", what="wait", name=s.res.name, note=s.res.note, shots=files)
                    if self.on_ask is not None:
                        try:
                            self.on_ask("有个画面我认不出来，请你在模拟器里手动点过去，我会接着跑。")
                        except Exception:  # noqa: BLE001 —— 通知发不出去不影响别的
                            pass
                prev = None
            elif s.res.wait:
                unknown_since = None
                if not quiet and s.res.name != last_note:
                    self.log.say(f"      …{s.res.name}", detail=True)
                    last_note = s.res.name
                prev = None
            else:
                unknown_since = None
                self.last_page, self.known_at = s.page, now
                ok = False
                if settled == s.page:                # 调用方刚说过“这个页面我已经等它稳了”：这一眼就算数
                    self.log.event("see", page=s.page, name=s.res.name, page_kind=s.res.kind, score=round(s.res.score, 3),
                                   fast=True, ms=round(s.ms), looks=looks)
                    ok = True
                elif prev is None or prev.page != s.page:
                    since = now
                elif now - since >= self.limits.settle_pages.get(s.page, self.limits.settle):
                    self.log.event("see", page=s.page, name=s.res.name, page_kind=s.res.kind, score=round(s.res.score, 3),
                                   ms=round(s.ms), looks=looks)
                    ok = True
                if ok:
                    if ask_since is not None:        # 刚才在等你：认出来了，接着跑。记一笔，流程会把记着的进度按现在的画面重来
                        waited = now - ask_since
                        self.hand_asks.append(round(waited, 1))
                        self.log.say(f"      认出来了（现在是「{s.res.name}」），等了你 {waited:.0f} 秒，接着跑。")
                        self.log.event("ask_hand", what="resume", page=s.page, waited=round(waited, 1))
                    return s
                prev = s
            if ask_since is not None:                # 等你的时候不算“卡死”（不然会去关游戏重开）
                start = now
            patient = self.recovery is not None and self.recovery.recovering     # 从标题画面进游戏要加载很久，有时还要下载
            if now - start > (max(self.limits.wait_timeout, 600.0) if patient else self.limits.wait_timeout) + self.limits.unknown_timeout:
                if self.recovery is not None and self.recovery.stuck(now - start):      # 卡死：关掉游戏重开，再走回来
                    unknown_since, prev, start = None, None, time.time()
                    continue
                files = self.log.dump_recent("stuck")
                self.log.event("halt", why="stuck", shots=files)
                raise Halt(f"等了 {now - start:.0f} 秒，画面一直没有停在能操作的页面上")
            self.pause(self.limits.poll)

    def hand_over(self, seen: Seen, what: str) -> None:
        """这一步工具拿不准：单步模式下请你来点，点完回车；自动模式下直接停。"""
        self.log.shot(seen.img, f"{seen.page}_handover", png=True)
        if not self.step_mode:
            raise Halt(what)
        self.step_no += 1
        self.log.say(f"[第 {self.step_no} 步] 现在是：{seen.res.name}")
        self.log.say(f"      {what}")
        self.log.event("hand_over", page=seen.page, what=what)
        t_ask = time.time()
        ans = self.ask("      请你在游戏里点好，然后回车；q = 退出 > ").strip().lower()
        self.t0 += time.time() - t_ask
        if ans == "q":
            raise Stopped("你选择了退出")

    def pause(self, seconds: float) -> None:
        """停手等着（游戏动画、页面切换）：正好趁这段时间把下一张图抓上来。"""
        self._check_limits()
        if seconds >= 0.08:
            self._start_prefetch()
        self.stop.sleep(seconds)

    def release(self, seen: Seen, label: str) -> None:
        """点了以后等了一会儿页面没走：补发一次抬手（游戏可能没收到刚才那一下的抬手，还当按着；见 Device.release）。"""
        fn = getattr(self.dev, "release", None)
        codes = fn() if callable(fn) else []
        self.log.say(f"      点了「{label}」以后页面没变：补发一次抬手（游戏可能没收到刚才那一下的抬手，还当按着）。")
        self.log.event("release_extra", page=seen.page, label=label, up=codes)

    def wait_leave(self, page: str, timeout: float = 8.0) -> bool:
        """等当前页面消失（点击生效的标志）。超时返回 False。"""
        end = time.time() + timeout
        while time.time() < end:
            self._check_limits()
            s = self.look()
            if s.page != page:
                return True
            self.pause(self.limits.poll)
        return False

    # ---- 点 ----
    def _skip_old_window(self, seen: Seen, label: str) -> bool:
        """页面名相同也可能已换人或换商品，旧坐标不能沿用。"""
        if not self._window_recheck and getattr(seen, "t", 0.0) >= self._window_invalid_before:
            return False
        self.log.event("skip_changed", page=seen.page, now=seen.page, label=label, why="window_lag")
        return True

    def swipe(self, seen: Seen, start: tuple[float, float], end: tuple[float, float], label: str,
              duration: float | None = None, on_tick: Any = None, hold_end: float | None = None) -> str:
        """在 seen 这个页面上从 start 拖到 end（1280×720 坐标）。返回值和 tap 一样。"""
        self._check_limits()
        self.step_no += 1
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        d0, d1 = (start[0] * sx, start[1] * sy), (end[0] * sx, end[1] * sy)
        self.log.say(f"[第 {self.step_no} 步] 现在是：{seen.res.name}", detail=not self.step_mode)      # 单步模式要你点头：细节照常给你看
        self.log.say(f"      打算：{label}（从 {d0[0]:.0f}, {d0[1]:.0f} 拖到 {d1[0]:.0f}, {d1[1]:.0f}）", detail=not self.step_mode)
        # 地图的操作箭头会盖住图标、连线。自动扫图只把起止坐标写入 swipe 事件，留原画面复盘。
        frame = seen.img if seen.page == "map" and not self.step_mode else _arrow(seen.img, d0, d1)
        shot = self.log.shot(frame, f"{seen.page}_{self.step_no:02d}")
        if self.step_mode:
            t_ask = time.time()
            ans = self.ask("      回车 = 执行；m = 这一步我自己拖；a = 后面都自动；q = 退出 > ").strip().lower()
            self.t0 += time.time() - t_ask
            if ans == "q":
                raise Stopped("你选择了退出")
            if ans == "a":
                self.step_mode = False
                self.log.event("auto_on", step=self.step_no)
                self.log.say("      好，后面不再逐步问了。想停随时按停止键。")
            if ans == "m":
                self.log.event("manual", page=seen.page, label=label, shot=shot)
                return "manual"
        else:
            self.human.wait(self._react(seen, False))
            self.stop.check()
        if self.yield_to_hands(seen.page):
            self.log.event("skip_changed", page=seen.page, now="", label=label, why="hands")
            return "changed"
        if time.time() - getattr(seen, "t", 0.0) >= RE_LOOK_MIN:      # 刚看过就不重复截一张（理由见 tap）
            again = self.look()
            if again.page != seen.page:
                self.log.say(f"      画面已经变成「{again.res.name}」了，这一下不拖，重新看。")
                self.log.event("skip_changed", page=seen.page, now=again.page, label=label)
                return "changed"
        if self._skip_old_window(seen, label):
            return "changed"
        t0 = time.time()
        self._own_touch(True)
        try:
            self.human.swipe(d0, d1, duration, on_tick=on_tick, hold_end=hold_end)
        finally:
            self._own_touch(False)
            self._tap_at = time.monotonic()
            self._drop_prefetch()
        self.taps += 1
        if not self.step_mode:
            self.log.did(f"  {seen.res.name}：{label}")
        self.log.event("swipe", page=seen.page, label=label, start=[round(v) for v in d0], end=[round(v) for v in d1],
                       seconds=round(time.time() - t0, 2), shot=shot,
                       down=getattr(self.dev, "last_down", None), up=getattr(self.dev, "last_up", None))
        return "tapped"

    def _react(self, seen: Seen, think: bool) -> float:
        """点之前还要等多久。反应时间（think=True 是“想一想”的时间）从看到这个画面那一刻算起：
        中间认卡、排队伍、推演已经花掉的时间算在里面，只补上还差的那一截；最少也留一小下（REACT_FLOOR）。"""
        want = self.human.react_delay(think)
        spent = max(0.0, time.time() - getattr(seen, "t", time.time()))
        return max(min(want, REACT_FLOOR), want - spent)

    def tap(self, seen: Seen, box: NBox, label: str, think: bool = False, card: bool = False) -> str:
        """在 seen 这个页面上点 box。返回 "tapped" / "manual"（你选择自己点）/ "changed"（画面已经变了，没点）。
        card：点的是名单里的卡（编队名单、成员栏）：按得更短，按久了游戏会当成长按。"""
        self._check_limits()
        self.step_no += 1
        dbox = self.to_device(box)
        cx, cy = dbox[0] + dbox[2] / 2, dbox[1] + dbox[3] / 2
        self.log.say(f"[第 {self.step_no} 步] 现在是：{seen.res.name}", detail=not self.step_mode)
        self.log.say(f"      打算：点「{label}」（屏幕坐标 {cx:.0f}, {cy:.0f} 附近）", detail=not self.step_mode)
        shot = self.log.shot(_mark(seen.img, dbox), f"{seen.page}_{self.step_no:02d}")
        if self.step_mode:
            t_ask = time.time()
            ans = self.ask("      回车 = 执行；m = 这一步我自己点；a = 后面都自动；q = 退出 > ").strip().lower()
            self.t0 += time.time() - t_ask           # 等你回车的时间不算进时间上限
            if ans == "q":
                raise Stopped("你选择了退出")
            if ans == "a":
                self.step_mode = False
                self.log.event("auto_on", step=self.step_no)
                self.log.say("      好，后面不再逐步问了。想停随时按停止键。")
            if ans == "m":
                self.log.event("manual", page=seen.page, label=label, shot=shot)
                self.log.say("      好，你来点，我看着。")
                return "manual"
        else:
            t_react = time.time()
            self.human.wait(self._react(seen, think))
            react_ms = (time.time() - t_react) * 1000
            self.stop.check()
        if self.yield_to_hands(seen.page):           # 你刚才自己点过：就算还是同一个页面，里面选了什么也可能变了
            self.log.event("skip_changed", page=seen.page, now="", label=label, why="hands")
            return "changed"
        # 等的这段时间里画面可能变了：点之前再看一眼。刚看过（0.45 秒以内）就不重复截一张——
        # ADB 截图一眼要 0.17 秒，一次点击多截一张，一局就是几十秒（2026-12-08）
        age = time.time() - getattr(seen, "t", 0.0)
        if age < RE_LOOK_MIN:
            relook_ms = 0.0
        else:
            again = self.look()
            relook_ms = again.ms
            if again.page != seen.page:
                self.log.say(f"      画面已经变成「{again.res.name}」了，这一下不点，重新看。")
                self.log.event("skip_changed", page=seen.page, now=again.page, label=label)
                return "changed"
        if self._skip_old_window(seen, label):
            return "changed"
        self._own_touch(True)
        t_act = time.time()
        try:
            rec = self.human.tap(dbox, label, card=card)
        finally:
            self._own_touch(False)
        act_ms = (time.time() - t_act) * 1000
        self._tap_at = time.monotonic()               # 点下去的时刻（单调钟）：比它早开始抓的图一律不算「点之后」的画面
        self._drop_prefetch()                        # 点完之前抓的那张已经过期了（还是点之前的画面），扔掉
        self.taps += 1
        self.press_held.append(round(rec.held_ms, 1))
        pinned = bool(getattr(rec, "pinned", False))
        self.press_pinned += pinned
        self.log.event("tap", page=seen.page, label=label, x=rec.x, y=rec.y, press_ms=round(rec.press_ms, 1),
                       held_ms=round(rec.held_ms, 1), up=rec.up, drift=rec.drift, card=card, pinned=pinned, box=[round(v, 1) for v in dbox], shot=shot,
                       react=round(react_ms), relook=round(relook_ms), act=round(act_ms))
        if rec.held_ms > LATE_MS:                    # 抬手晚了：游戏可能当成长按（编队名单上会弹出「角色详情」，流程会自己关掉、补点）
            self.log.event("late_up", page=seen.page, label=label, press_ms=round(rec.press_ms, 1), held_ms=round(rec.held_ms, 1), card=card)
            self.log.say(f"      这一下抬手晚了：计划按 {rec.press_ms:.0f} 毫秒，实际 {rec.held_ms:.0f} 毫秒。", detail=True)
        if rec.up and rec.up != [0]:                 # 抬手第一次没成功：补发过了，记一笔（查「点击变成长按」用）
            ok = rec.up[-1] == 0
            self.log.say(f"      抬手第一次没送进去（接口返回 {rec.up[0]}），补发了一次，{'这次成功' if ok else '还是没成功'}。", detail=ok)
        self.log.say(f"      点了 ({rec.x}, {rec.y})，按了 {rec.press_ms:.0f} 毫秒", detail=True)
        if not self.step_mode:
            self.log.did(f"  {seen.res.name}：点「{label}」")
        return "tapped"


def _arrow(img: np.ndarray, p0: tuple[float, float], p1: tuple[float, float]) -> np.ndarray:
    import cv2
    out = img.copy()
    cv2.arrowedLine(out, (int(p0[0]), int(p0[1])), (int(p1[0]), int(p1[1])), (0, 0, 255), 4, tipLength=0.06)
    return out


def _mark(img: np.ndarray, dbox: tuple[float, float, float, float]) -> np.ndarray:
    import cv2
    out = img.copy()
    x, y, w, h = (int(round(v)) for v in dbox)
    cv2.rectangle(out, (x, y), (x + w, y + h), (0, 0, 255), 3)
    return out
