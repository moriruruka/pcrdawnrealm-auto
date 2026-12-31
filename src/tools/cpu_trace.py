r"""谁在吃 CPU：给「降 CPU」这件事留基线数据。

项目正在把模拟程序（PCRCalculatorServer）的 CPU 占用压下来，改之前得先知道时间到底花在哪。
这个工具每秒记一行：模拟程序占几个核、本进程（python）占几个核、模拟器主进程占几个核，
顺带记模拟程序的内存和模拟结果缓存的增长速度。跑一段，CSV 留着做前后对比；
stdout 和 CSV 同目录的同名 .txt 里有一段中文摘要，一眼能看出「改之前多少、改之后多少」。

怎么用（在 src 目录下；两种写法都行）：
    .venv\Scripts\python.exe -m tools.cpu_trace --seconds 60 --interval 1 --out logs\cpu_trace.csv
    .venv\Scripts\python.exe tools\cpu_trace.py --seconds 0          # 一直采到 Ctrl+C

参数：--seconds 总时长（默认 60，0 = 一直采到 Ctrl+C）、--interval 采样间隔秒（默认 1.0）、
--out CSV 路径（默认 logs\cpu_trace.csv）、--sim-pid 直接指定模拟程序的进程号（不给就自己找）、
--window 模拟器进程名/窗口标题里的关键字（默认 bluestacks, hd-player, mumu 都看）。
--sim-pid 要指真正在干活的那个进程：有的 venv 里 python.exe 只是个转发壳（跑代码的是它拉起的子进程），
壳自己不占 CPU，指到壳上读出来就是 0。

「占几个核」的口径：GetProcessTimes 的内核+用户时间增量除以墙钟增量（跟 ops/perf.py 一个读法），
1.0 = 一个逻辑处理器跑满，16 线程机器的 16.0 = 整机跑满。
emu_frame_gap_ms 这一列留空：模拟器的出帧节奏要靠抓窗口画面才量得准，不在这里拿别的东西凑数。
读不到的东西（进程退了、缓存库打不开）一律记空值，不吵不崩。
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import os
import sqlite3
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

SIM_EXE = "PCRCalculatorServer.exe"                       # 模拟程序的进程名
EMU_EXES = ("HD-Player.exe", "MuMuPlayer.exe", "NemuPlayer.exe")   # 三家模拟器的主进程名
EMU_WORDS = "bluestacks,hd-player,mumu"                   # --window 的默认值：进程名或窗口标题里带这些字就算
CACHE_NAME = "sim_cache.sqlite"                           # 模拟结果缓存（在运行目录里）
RUNTIME_NAME = "xinlongniang-pcr"                         # 运行目录名，跟 longniang_pcr/paths.py 一致
DEFAULT_OUT = "logs\\cpu_trace.csv"
DEFAULT_SECONDS = 60.0
DEFAULT_INTERVAL = 1.0
HEADER = ("ts", "sim_cores", "sim_working_set_mb", "python_cores", "emu_cores", "emu_frame_gap_ms", "cache_rows")
DIGITS = {"sim_cores": 3, "sim_working_set_mb": 1, "python_cores": 3,
          "emu_cores": 3, "emu_frame_gap_ms": 1, "cache_rows": 1}
HUNDRED_NS = 10_000_000.0                                 # GetProcessTimes 的单位是 100 纳秒：1 秒 = 1e7
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x00000002
MIN_INTERVAL = 0.05                                       # 再快就没意义（读一次进程本身也要几毫秒）


class _FILETIME(ctypes.Structure):
    """两个 32 位拼一个 64 位计数：GetProcessTimes 用它表示 100 纳秒。"""
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


class _MEMCOUNTERS(ctypes.Structure):
    """PROCESS_MEMORY_COUNTERS：只要 WorkingSetSize，别的字段按原样占位。"""
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    """PROCESSENTRY32W：CreateToolhelp32Snapshot 枚举进程用，末尾是 260 个宽字符的文件名。"""
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_MEM_FN: Any = None


def _kernel() -> Any:
    """kernel32 的函数签名。WinDLL 实例由 ctypes 自己缓存，重复设签名无害。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.GetProcessTimes.restype = ctypes.c_int
    k32.GetProcessTimes.argtypes = [ctypes.c_void_p, ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
                                    ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME)]
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    k32.Process32FirstW.restype = ctypes.c_int
    k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32NextW.restype = ctypes.c_int
    k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    return k32


def _mem_reader() -> Any:
    """GetProcessMemoryInfo：Win7 以后 kernel32 里有 K32 版，老系统在 psapi 里；都没有就返回 None。"""
    global _MEM_FN
    if _MEM_FN is None:
        for dll, name in (("kernel32", "K32GetProcessMemoryInfo"), ("psapi", "GetProcessMemoryInfo")):
            try:
                fn = getattr(ctypes.WinDLL(dll, use_last_error=True), name)
            except (OSError, AttributeError):
                continue
            fn.restype = ctypes.c_int
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MEMCOUNTERS), ctypes.c_ulong]
            _MEM_FN = fn
            break
    return _MEM_FN


def _ticks(ft: _FILETIME) -> int:
    """FILETIME 拼回一个 64 位计数（100 纳秒）。"""
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _invalid(handle: Any) -> bool:
    """句柄是不是 INVALID_HANDLE_VALUE / 空。"""
    return not handle or int(handle) == int(ctypes.c_void_p(-1).value or 0)


def _working_set(h: int) -> int | None:
    """常驻内存字节；读不到（权限、进程刚好退了）返回 None。"""
    fn = _mem_reader()
    if fn is None:
        return None
    try:
        mc = _MEMCOUNTERS()
        mc.cb = ctypes.sizeof(_MEMCOUNTERS)
        if not fn(h, ctypes.byref(mc), ctypes.sizeof(_MEMCOUNTERS)):
            return None
        return int(mc.WorkingSetSize)
    except Exception:  # noqa: BLE001 —— 内存读不到就当没有
        return None


def _reading(pid: int | None) -> tuple[int, int | None] | None:
    """一个进程的 (累计 CPU 时间（100 纳秒）, 常驻内存字节)。进程不在或读不到返回 None，不抛异常。"""
    if not pid or os.name != "nt":
        return None
    try:
        k32 = _kernel()
        mask = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
        h = k32.OpenProcess(mask, 0, int(pid))
        if not h:
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if _invalid(h):
            return None
        try:
            created, exited, kernel_t, user_t = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not k32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited),
                                       ctypes.byref(kernel_t), ctypes.byref(user_t)):
                return None
            return _ticks(kernel_t) + _ticks(user_t), _working_set(h)
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001 —— 进程刚退、权限不够，都当「读不到」
        return None


def _processes() -> list[tuple[int, str]]:
    """枚举所有进程的 (进程号, 可执行文件名)。快照建不起来就返回空表。"""
    out: list[tuple[int, str]] = []
    try:
        k32 = _kernel()
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if _invalid(snap):
            return out
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out.append((int(entry.th32ProcessID), str(entry.szExeFile)))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:  # noqa: BLE001 —— 枚举失败就是什么也没找到
        return []
    return out


def find_pid(exe_names: tuple[str, ...], words: tuple[str, ...] = ()) -> int | None:
    """按进程名找（快照枚举，不解析 tasklist）；进程名里带 words 的也算。同名好几个时先取精确匹配的。"""
    want = {n.lower() for n in exe_names}
    hits: list[tuple[int, str]] = []
    for pid, name in _processes():
        low = name.lower()
        if low in want or (words and any(w in low for w in words)):
            hits.append((pid, low))
    if not hits:
        return None
    hits.sort(key=lambda it: 0 if it[1] in want else 1)
    return hits[0][0]


def find_by_window(words: tuple[str, ...]) -> int | None:
    """进程名对不上时按可见窗口的标题再找一遍（模拟器窗口标题里就带 BlueStacks / MuMu 之类的字）。"""
    if not words:
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.IsWindowVisible.restype = ctypes.c_bool
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def each(hwnd: Any, _lparam: Any) -> bool:
            """逐个顶层窗口看标题；命中就记下进程号并停下（返回 False 结束枚举）。"""
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.lower()
            if not any(w in title for w in words):
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                found.append(int(pid.value))
                return False
            return True

        user32.EnumWindows(each, 0)
        return found[0] if found else None
    except Exception:  # noqa: BLE001 —— 窗口 API 用不了就当没找到模拟器
        return None


def _cache_path() -> Path | None:
    """缓存库在哪：跟 paths.py 一个规矩（LNPCR_RUNTIME 优先，否则 %LOCALAPPDATA%\\xinlongniang-pcr）。"""
    base = os.environ.get("LNPCR_RUNTIME") or os.path.join(
        os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")), RUNTIME_NAME)
    p = Path(base) / CACHE_NAME
    return p if p.is_file() else None


class _Probe:
    """一路进程（模拟程序 / 本进程 / 模拟器）：记住上一次的 CPU 时间和墙钟，差值就是这一段的核数。"""

    def __init__(self, exe_names: tuple[str, ...], words: tuple[str, ...] = (), fixed: int | None = None) -> None:
        self.exe_names = exe_names
        self.words = words
        self.fixed = fixed            # 命令行给的进程号：一直按它读，不自己找
        self.pid: int | None = fixed
        self._cpu: int | None = None
        self._wall: float | None = None

    def resolve(self) -> None:
        """没有进程号就找一次；上一个找的进程退了，下一段再找。"""
        if self.fixed:
            self.pid = self.fixed
            return
        if self.pid is None:
            self.pid = find_pid(self.exe_names, self.words)
            if self.pid is None and self.words:
                self.pid = find_by_window(self.words)

    def prime(self) -> None:
        """采一段之前的基线读数：不垫这一下，第一段只有时间没有增量。"""
        self.resolve()
        got = _reading(self.pid)
        if got is None:
            self._cpu, self._wall = None, None
        else:
            self._cpu, self._wall = got[0], time.perf_counter()

    def step(self) -> tuple[float | None, float | None]:
        """(这一段占几个核, 现在常驻内存 MB)。进程不在 = (None, None)，并把进程号清掉下次重找。"""
        now = time.perf_counter()
        got = _reading(self.pid)
        if got is None:
            if not self.fixed:
                self.pid = None
            self._cpu, self._wall = None, None
            return None, None
        cpu, ws = got
        cores = None
        if self._cpu is not None and self._wall is not None and now > self._wall and cpu >= self._cpu:
            cores = (cpu - self._cpu) / HUNDRED_NS / (now - self._wall)
        self._cpu, self._wall = cpu, now
        return cores, (ws / (1024.0 * 1024.0) if ws is not None else None)


class _CacheProbe:
    """模拟结果缓存（result 表）多少行；只读打开（uri=...?mode=ro），打不开就一直空着。"""

    def __init__(self) -> None:
        self.path = _cache_path()
        self.conn: Any = None
        self._rows: int | None = None
        self._wall: float | None = None
        if self.path is not None:
            try:
                uri = "file:{}?mode=ro".format(urllib.parse.quote(self.path.as_posix(), safe="/:"))
                conn = sqlite3.connect(uri, uri=True, timeout=2.0)
                conn.execute("select count(*) from result").fetchone()
                self.conn = conn
            except Exception:  # noqa: BLE001 —— 库还没建、被独占、表不在：都留空
                self.conn = None

    def _count(self) -> int | None:
        """现在有多少行；查不到返回 None。"""
        if self.conn is None:
            return None
        try:
            got = self.conn.execute("select count(*) from result").fetchone()
            return int(got[0]) if got else None
        except Exception:  # noqa: BLE001
            return None

    def step(self) -> float | None:
        """这一段每秒新增多少行（只增不减；库被清过就记 0）。"""
        rows = self._count()
        if rows is None:
            return None
        now = time.perf_counter()
        per_s = None
        if self._rows is not None and self._wall is not None and now > self._wall:
            per_s = max(0.0, (rows - self._rows) / (now - self._wall))
        self._rows, self._wall = rows, now
        return per_s


class Tracer:
    """一趟采样的总调度：三路进程 + 缓存，一段一行。"""

    def __init__(self, interval: float, sim_fixed: int | None, words: tuple[str, ...]) -> None:
        self.interval = max(MIN_INTERVAL, float(interval))
        self.sim = _Probe((SIM_EXE,), (), sim_fixed)
        self.me = _Probe((), (), os.getpid())
        self.emu = _Probe(EMU_EXES, words)
        self.cache = _CacheProbe()

    def prime(self) -> None:
        """各读一次当基线。"""
        for probe in (self.sim, self.me, self.emu):
            probe.prime()
        self.cache.step()

    def sample(self) -> dict[str, Any]:
        """采一行：拿不到的值是 None（写 CSV 时是空串）。"""
        sim_cores, sim_mb = self.sim.step()
        py_cores, _py_mb = self.me.step()
        emu_cores, _emu_mb = self.emu.step()
        return {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sim_cores": sim_cores,
            "sim_working_set_mb": sim_mb,
            "python_cores": py_cores,
            "emu_cores": emu_cores,
            "emu_frame_gap_ms": None,     # 要抓画面才量得准，这里不凑数
            "cache_rows": self.cache.step(),
        }

    @property
    def sim_pid(self) -> int | None:
        return self.sim.pid

    @property
    def emu_pid(self) -> int | None:
        return self.emu.pid


def _fmt(value: float | None, digits: int) -> str:
    """空值写空串，有数按位数写。"""
    return "" if value is None else f"{value:.{digits}f}"


def _avg(values: list[float]) -> float:
    """平均；空表当 0（调用前已经判过空）。"""
    return sum(values) / len(values) if values else 0.0


def _col(records: list[dict[str, Any]], key: str) -> list[float]:
    """某一列里不是空值的那些数。"""
    return [float(r[key]) for r in records if r.get(key) is not None]


def summarize(records: list[dict[str, Any]], span: float, interval: float,
              sim_pid: int | None, emu_pid: int | None) -> str:
    """采完之后那段中文摘要：区间、三路核数、缓存增长速度，最后一句判断。"""
    cpus = max(1, int(os.cpu_count() or 1))
    sim = _col(records, "sim_cores")
    py = _col(records, "python_cores")
    emu = _col(records, "emu_cores")
    ws = _col(records, "sim_working_set_mb")
    cache = _col(records, "cache_rows")

    out = [f"采样区间：{span:.1f} 秒，{interval:.1f} 秒一行，共 {len(records)} 行"]
    if sim:
        out.append(f"模拟程序（{SIM_EXE}，PID {sim_pid}）：平均 {_avg(sim):.1f} 核，峰值 {max(sim):.1f} 核"
                   + (f"；平均内存 {_avg(ws):.0f} MB" if ws else ""))
    else:
        out.append(f"模拟程序（{SIM_EXE}）：没找到（或采样中途退出了），sim_cores 这一列是空的")
    out.append(f"本进程（python，PID {os.getpid()}）：平均 {_avg(py):.2f} 核"
               + (f"，峰值 {max(py):.2f} 核" if py else ""))
    if emu:
        out.append(f"模拟器（PID {emu_pid}）：平均 {_avg(emu):.2f} 核，峰值 {max(emu):.2f} 核")
    else:
        out.append("模拟器：没找到（进程名和窗口标题里都没有 bluestacks / hd-player / mumu 这类字）")
    if cache:
        out.append(f"缓存（result 表）：每秒新增 {_avg(cache):.1f} 行（平均），峰值 {max(cache):.1f} 行")
    else:
        out.append(f"缓存（result 表）：读不到（{CACHE_NAME} 没打开），cache_rows 这一列是空的")

    bits: list[str] = []
    if sim:
        mean = _avg(sim)
        bits.append(f"模拟程序平均占 {mean:.1f} 核（{cpus} 线程机器的 {mean / cpus * 100:.0f}%）")
    else:
        bits.append("没抓到模拟程序，这次只有本进程和模拟器的数")
    if cache:
        bits.append(f"缓存每秒新增 {_avg(cache):.0f} 行")
    out.append("判断：" + "，".join(bits) + "。")
    return "\n".join(out)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """命令行：跟 README 里写的一致，--seconds 0 就是一直采到 Ctrl+C。"""
    ap = argparse.ArgumentParser(prog="cpu_trace", description="谁在吃 CPU：模拟程序/本进程/模拟器的核数采样")
    ap.add_argument("--seconds", type=float, default=DEFAULT_SECONDS, help="总时长（秒）；0 = 一直采到 Ctrl+C")
    ap.add_argument("--interval", type=float, default=DEFAULT_INTERVAL, help="采样间隔（秒，默认 1.0）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="CSV 路径（默认 logs\\cpu_trace.csv）")
    ap.add_argument("--sim-pid", dest="sim_pid", type=int, default=None, help="模拟程序的进程号；不给就自己找")
    ap.add_argument("--window", default=EMU_WORDS, help="模拟器进程名/窗口标题里的关键字，逗号分隔")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """采一段、写 CSV、打摘要。返回码 0 = 正常（哪怕一个进程都没找到）。"""
    args = parse_args(argv)
    interval = max(MIN_INTERVAL, float(args.interval))
    seconds = max(0.0, float(args.seconds))
    words = tuple(w.strip().lower() for w in str(args.window).split(",") if w.strip())

    out_path = Path(str(args.out)).expanduser()
    if not out_path.is_absolute():
        out_path = Path.cwd() / out_path
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass                                                   # 目录都建不出来，下面 open 自己会报

    tracer = Tracer(interval, args.sim_pid, words)
    tracer.prime()

    records: list[dict[str, Any]] = []
    want = int(round(seconds / interval)) if seconds > 0 else 0   # 0 = 不限
    started = time.perf_counter()
    try:
        with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(HEADER)
            fh.flush()
            done = 0
            while want <= 0 or done < want:
                done += 1
                gap = started + done * interval - time.perf_counter()
                if gap > 0:
                    time.sleep(gap)
                row = tracer.sample()
                records.append(row)
                writer.writerow([row["ts"]] + [_fmt(row[k], DIGITS[k]) for k in HEADER[1:]])
                fh.flush()                                     # 中途 Ctrl+C 也不丢已经采到的
    except KeyboardInterrupt:
        pass                                                   # 手停的：照样出摘要

    span = time.perf_counter() - started
    text = summarize(records, span, interval, tracer.sim_pid, tracer.emu_pid)
    print(text)
    txt_path = out_path.with_suffix(".txt")
    try:
        txt_path.write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass                                                   # 摘要文件写不了也不影响 CSV
    print(f"CSV：{out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
