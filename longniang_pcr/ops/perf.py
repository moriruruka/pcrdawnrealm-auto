"""性能档位：模拟程序（PCRCalculator）能用几个 CPU 线程、优先级多高（2026-12-04 12:25 用户要的）。

判断模块每做一次决定，都让模拟程序把能用的线程全部跑满几秒（首领战更久）；训练的时候一直跑满。
- 高：全部逻辑处理器，普通优先级（原来的样子）
- 中：一半（编号大的那一半；编号小的那一半留给你用），优先级「低于正常」
- 低：八分之一（至少 1 个；8 核 16 线程的电脑上是 2 个线程，也就是 1 个核），优先级「低于正常」——开着基本不影响用电脑
迷宫开始时按选项设到模拟程序那个进程上，跑完不改回（2026-12-04 16:01 用户定；以前跑完改回「高」）：模拟程序是界面开着的那一个，
之后一直按这一档跑，直到下次开始跑迷宫时按那时选的档位重设；关掉界面再开，模拟程序重新启动，回到「高」，开始跑时再设上。

档位低了，同样的判断时间里算得少。EQUIV：同样多的模拟，这一档要花高性能的几倍时间（在用户电脑上实测，见开发记录）；
界面上那一行「低性能 X 秒 ≈ 中性能 Y 秒 ≈ 高性能 Z 秒」就照它算。
"""
from __future__ import annotations

import ctypes
import os
from typing import Any

LEVELS = ("低", "中", "高")
DEFAULT = "高"
SHARE = {"低": 0.125, "中": 0.5, "高": 1.0}
# 2026-12-07 实测（本机 8 核 16 线程，PCRCalculatorServer 2.11.1，区域 5 首领战、每场约 3900 帧、chunk=96）：
#   不限速 219.7 场/秒（10.1 核用量）→ 中档（一半线程 + 低于正常）在本机 ≈135 场/秒（6.3 核）
#   低档（1/8 线程 + 低于正常）≈43 场/秒（1.75 核）。旧的「高 153.9、中 99.9、低 29.4」来自 tools/dev/perf_bench.py，
#   那个脚本在这个 fork 里不存在，数字无法复现，只当参考别当准。
# 另外速率上限（Job 对象）与线程亲和是两件事：亲和只管线程数，Job 速率才真的把 CPU 份额压住（有约 1 秒过冲）。
EQUIV = {"低": 5.2, "中": 1.6, "高": 1.0}    # 场/秒之比 219.7/43≈5.1、219.7/135≈1.6
NORMAL, BELOW_NORMAL = 0x00000020, 0x00004000
PRIORITY = {"低": BELOW_NORMAL, "中": BELOW_NORMAL, "高": NORMAL}
PRIORITY_CN = {NORMAL: "普通", BELOW_NORMAL: "低于正常"}
MAX_MASK_CPUS = 64                                  # 亲和性掩码一次只管一个处理器组（64 个）


def cpu_count() -> int:
    return max(1, min(int(os.cpu_count() or 1), MAX_MASK_CPUS))


def level_of(value: Any) -> str:
    v = str(value or "").strip()
    return v if v in LEVELS else DEFAULT


def plan(level: str, cpus: int | None = None) -> tuple[int, int, int]:
    """(亲和性掩码, 用几个逻辑处理器, 优先级)。用编号最大的那几个。"""
    n = cpus or cpu_count()
    level = level_of(level)
    used = n if level == "高" else max(1, int(round(n * SHARE[level])))
    mask = ((1 << used) - 1) << (n - used)
    return mask, used, PRIORITY[level]


def describe(level: str, cpus: int | None = None) -> str:
    n = cpus or cpu_count()
    _mask, used, prio = plan(level, n)
    if level_of(level) == "高":
        return f"高（模拟程序用全部 {n} 个线程，普通优先级）"
    return f"{level_of(level)}（模拟程序只用 {n} 个线程里的 {used} 个，优先级「{PRIORITY_CN[prio]}」）"


def equivalent(seconds: float, level: str) -> float:
    """高性能下想 seconds 秒，换到这一档要想多久才算得差不多一样多。"""
    return float(seconds) * EQUIV[level_of(level)]


def apply(pid: int | None, level: str, cpus: int | None = None) -> tuple[bool, str]:
    """把档位设到模拟程序那个进程上。返回 (成没成, 说明)。不是 Windows / 没有进程号 / 调不成都返回 False，不抛异常。"""
    if not pid:
        return False, "不知道模拟程序的进程号"
    if os.name != "nt":
        return False, "只在 Windows 上调"
    mask, used, prio = plan(level, cpus)
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenProcess(0x0200 | 0x1000, 0, int(pid))      # PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False, f"打不开模拟程序的进程（错误 {ctypes.get_last_error()}）"
        try:
            ok1 = bool(k32.SetProcessAffinityMask(h, mask))
            ok2 = bool(k32.SetPriorityClass(h, prio))
        finally:
            k32.CloseHandle(h)
        if not (ok1 and ok2):
            return False, f"设不上（{'线程数' if not ok1 else '优先级'}没改成，错误 {ctypes.get_last_error()}）"
        return True, describe(level, cpus)
    except Exception as e:  # noqa: BLE001 —— 调不成照常跑，只是档位不起作用
        return False, f"{type(e).__name__}: {e}"


def read(pid: int | None) -> tuple[int, int] | None:
    """(亲和性掩码, 优先级)：核对设上没有（测试用）。读不到返回 None。"""
    if not pid or os.name != "nt":
        return None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
        k32.GetPriorityClass.restype = ctypes.c_ulong
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenProcess(0x1000, 0, int(pid))
        if not h:
            return None
        try:
            pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if not k32.GetProcessAffinityMask(h, ctypes.byref(pm), ctypes.byref(sm)):
                return None
            return int(pm.value), int(k32.GetPriorityClass(h))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 硬闸门：Job 对象的 CPU 速率上限（2026-12-07 加的）
# 档位只改亲和性和优先级，管不住「模拟程序开 16 个线程、总能把能用的线程吃满」这件事：中档给 8 个线程、
# 后台一小步接一小步地算，那 8 个线程照样是满的，模拟器渲染就没核可用。
# Job 对象的 CPU 速率上限是 Windows 内核保证的硬限额：每秒最多给这个进程「整机 CPU 的百分之几」，跟它开几个线程无关。
# 后台提前算的时候压到 BACKGROUND_SHARE，当场答题（只有几秒）放开到 100%。
JOB_CPU_RATE_CONTROL = 15
CPU_RATE_ENABLE = 0x1
CPU_RATE_HARD_CAP = 0x4
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
BACKGROUND_SHARE = 0.30               # 后台最多占整机 CPU 的三成（16 线程的机器 ≈ 4.8 个线程）
FOREGROUND_SHARE = 1.0                # 当场答题：不限


class _RateInfo(ctypes.Structure):
    """JOBOBJECT_CPU_RATE_CONTROL_INFORMATION 的「只要速率」形态：ControlFlags + CpuRate，共 8 字节。

    CpuRate 是万分之一（3000 = 整机 CPU 的 30%）。第三段 MinMaxRate 只在
    CPU_RATE_CONTROL_MIN_MAX_RATE 时才用；带上它把长度传成 12，Windows 会直接
    回 ERROR_BAD_LENGTH(24) 什么都不设（2026-12-07 实测：8 字节成功、12/16 字节全报 24）。"""
    _fields_ = [("ControlFlags", ctypes.c_ulong), ("CpuRate", ctypes.c_ulong)]


class Gate:
    """把模拟程序关进一个 Job 对象，用 CPU 速率上限给它设硬闸门。设不上就 active=False，调用方照原来的样子跑。

    2026-12-07 评审（astra）指出的问题：以前 set_rate / set_priority 的返回值被丢掉，_start_gate 无条件记 ok=True，
    限速失败也会被记成成功。现在两个 setter 都把「这一次成没成、错误码多少」留在 last 里，
    由调用方决定怎么记；关闭时也要核对「速率真的放开了、优先级真的还原了」再关句柄。
    另外 OpenProcess / AssignProcessToJobObject 的错误码在 CloseHandle **之前**取（CloseHandle 成功不会改 last error，
    但失败会，先取才准）。"""

    def __init__(self, pid: int | None):
        self.pid = int(pid or 0)
        self.job: int | None = None
        self.why = ""
        self.prio0: int | None = None          # 接过来的时候的优先级类：关闭时还原
        self.target = {"live": None, "rate": None, "prio": None}
        self.last: dict[str, Any] = {}         # 最近一次 set_rate / set_priority / close 的结果（给运行记录用）
        if not self.pid:
            self.why = "不知道模拟程序的进程号"
            return
        if os.name != "nt":
            self.why = "只在 Windows 上设"
            return
        try:
            k32 = self._k32()
            job = k32.CreateJobObjectW(None, None)
            if not job:
                self.why = f"建不了 Job（错误 {ctypes.get_last_error()}）"
                return
            h = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE | 0x0200 | 0x1000, 0, self.pid)
            if not h:
                err = ctypes.get_last_error()
                k32.CloseHandle(job)
                self.why = f"打不开模拟程序的进程（错误 {err}）"
                return
            try:
                prio0 = int(k32.GetPriorityClass(h)) or None
                ok = bool(k32.AssignProcessToJobObject(job, h))
                err = 0 if ok else ctypes.get_last_error()
            finally:
                k32.CloseHandle(h)
            if not ok:
                k32.CloseHandle(job)
                self.why = f"模拟程序进不了 Job（错误 {err}）"
                return
            self.job, self.prio0 = job, prio0
        except Exception as e:  # noqa: BLE001 —— 设不上照常跑
            self.why = f"{type(e).__name__}: {e}"

    _K32: Any = None                    # 模块级缓存：每次切档都新建 WinDLL 包装并重写 6 个 argtypes 太浪费（评审 neon）

    @classmethod
    def _k32(cls) -> Any:
        if cls._K32 is not None:
            return cls._K32
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
        k32.GetPriorityClass.restype = ctypes.c_ulong
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        cls._K32 = k32
        return k32

    @property
    def active(self) -> bool:
        return self.job is not None

    def set_rate(self, share: float) -> bool:
        """最多占整机 CPU 的 share（0.30 = 三成；内核每秒按这个限额给时间片）。返回这一次成没成，细节在 self.last["rate"]。"""
        if self.job is None:
            self.last["rate"] = {"ok": False, "why": "还没关进 Job"}
            return False
        rate = int(max(1, min(10000, round(float(share) * 10000))))
        try:
            info = _RateInfo(CPU_RATE_ENABLE | CPU_RATE_HARD_CAP, rate)
            ok = bool(self._k32().SetInformationJobObject(self.job, JOB_CPU_RATE_CONTROL,
                                                         ctypes.byref(info), ctypes.sizeof(info)))
            err = 0 if ok else ctypes.get_last_error()
        except Exception as e:  # noqa: BLE001
            ok, err = False, f"{type(e).__name__}: {e}"
        self.last["rate"] = {"ok": ok, "share": share, "rate": rate, "err": err}
        if not ok and not self.why:
            self.why = f"设不上速率上限（错误 {err}；结构该是 {ctypes.sizeof(_RateInfo())} 字节）"
        return ok

    def set_priority(self, prio: int) -> bool:
        """优先级也一起改（后台「低于正常」、当场答题按这一档）。返回这一次成没成，细节在 self.last["prio"]。"""
        if not self.pid or os.name != "nt":
            self.last["prio"] = {"ok": False, "why": "没有进程号或不是 Windows"}
            return False
        ok, err = False, 0
        try:
            k32 = self._k32()
            h = k32.OpenProcess(0x0200 | 0x1000, 0, self.pid)
            if not h:
                err = ctypes.get_last_error()
            else:
                try:
                    ok = bool(k32.SetPriorityClass(h, int(prio)))
                    err = 0 if ok else ctypes.get_last_error()
                finally:
                    k32.CloseHandle(h)
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
        self.last["prio"] = {"ok": ok, "prio": int(prio), "err": err}
        return ok

    def close(self) -> dict[str, Any]:
        """放开（速率回到 100%、优先级还原成接过来时的那个），核对一遍，再关掉 Job 句柄
        （没设 KILL_ON_JOB_CLOSE，关句柄不会杀进程）。返回还原结果，调用方记进运行记录。"""
        if self.job is None:
            return {"ok": True, "why": "本来就没关进 Job"}
        ok_rate = self.set_rate(1.0)
        ok_prio = True if self.prio0 is None else self.set_priority(self.prio0)
        try:
            self._k32().CloseHandle(self.job)
        except Exception:  # noqa: BLE001
            pass
        self.job = None
        out = {"ok": bool(ok_rate and ok_prio), "rate": self.last.get("rate"), "prio": self.last.get("prio")}
        self.last["close"] = out
        return out

