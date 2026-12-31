"""模拟接入：判断模块只通过这里问 PCRCalculator。启动和关闭模拟程序、批量发请求、读结果、缓存、读游戏资料。

谁开的谁关：新龙娘pcr 的窗口一打开就在后台开模拟程序（它是「主人」，退出时关掉）；跑迷宫、扫描这些子程序看到它已经开着，
就直接接上去用（不再另开一个，也不关它）。没有窗口、从命令行直接跑的时候，子程序自己开、自己关。
开着的那一个写在运行目录的 sim_server.json 里（端口、进程号、模拟程序的身份、这次加载的数据版本）。

模拟程序没装、起不来、中途退出时不中断：状态变成「没接模拟」并写明原因，判断模块据此退回只用训练数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import paths
from longniang_pcr.account.store import Account
from longniang_pcr.sim import install
from longniang_pcr.sim import request as R
from longniang_pcr.sim.availability import UnitCoverage, prepare_batch
from longniang_pcr.sim.cache import ResultCache
from longniang_pcr.sim.gamedata import GameData
from longniang_pcr.sim.netwatch import QUIET_LIMIT, NetWatch, explain_stall
from longniang_pcr.sim.server import Server, ServerInfo, find_exe, memory_mb, open_local, port_in_use

READY = "在"
PREPARING = "模拟正在准备"
OFF = "没接模拟"
CN_VERSION = re.compile(r"^\d{12}$")              # 国服数据版本就是时间：202611302102 = 2026-11-30 21:02
DEFAULT_VERSION_DATA = {"useJP": False}           # 只改「用国服数据」这一项，别的（日服角色数据版本、取最新国服数据）用模拟程序自己的默认
MEMO_MAX = 200_000                                # 内存里记多少场结果（再多就清掉重记）
RETRY_WAITS = (3.0, 7.0, 15.0)                    # 模拟程序一时没回答（训练里每半小时左右有一次 WinError 10060）：隔这么久重发，三次都不通才算它出问题
WARM_CHUNK = 16                                   # 热身每批几场（第一次要下载资源时一批要很久，批小一点进度报得勤）
WATCHED_TIMEOUT = 6 * 3600.0                      # 热身那种「边等边看」的请求：连接本身的时限（真正决定放弃的是日志很久没动静）
WATCH_EVERY = 1.0                                 # 边等边看：每隔这么久看一眼（停止、日志、模拟程序还在不在）
# 一局里面的模拟请求（不是热身）等久了也看模拟程序自己的日志（2026-12-06 排查包 182357：它在现下热身没用到的战斗资源、连不上日服的服务器，
# 判断模块等它，工具一声不响地停在三选一上 25 分钟）
MIN_LIMIT = 60.0                                  # 一批模拟最少等这么久才算没回答（一场 3 秒，少于 20 场的批也按 60 秒）
SLOW_SAY = 20.0                                   # 一批等了这么久还在现下资源：每隔这么久往运行记录里写一句下到哪了
DL_STALL = 180.0                                  # 现下资源从第一次没下成起，这么久一个也没下好：多半连不上，不等了
DL_MOVING = 150.0                                 # 模拟程序的日志这么久内还有下载的新消息：算它还在下，不按「没回答」的时限算
# 2026-12-08 实测：一次印记判断卡了 191.8 秒，逐行读运行记录才发现是模拟程序「一时没回答、隔 10 秒重发，通了」。
# 根因是模拟程序自己在日志里写 battle stuck detected（某一场打不完，它把那个请求原样打出来，要等看门狗把它掐掉才继续），
# 而我们这一批的时限是 max(60, 3 × 场数) 秒——96 场就是 288 秒，正好整段干等。这里两道闸：认得出卡死就立刻放弃这一批、
# 把那一场记成「算不了」（以后不再送给它算）；认不出也别等过 MAX_BATCH_WAIT 秒。
MAX_BATCH_WAIT = 100.0                            # 一批最多等这么久（正常一批 0.5~5 秒；首领 96 场也就十几秒）
STUCK_WAIT = 30.0                                 # 重发时用更短的时限：真卡住的批不用再等一遍长时限
MAX_FAILS = 6                                     # 一批「认不出是哪一场」的连续超时最多这么多次（够二分到单场）
# 模拟程序的自愈（2026-12-12）：同一个 PCRCalculatorServer 连着跑一小时后会「变钝」——请求都接着，但算得极慢，
# 而进程 CPU 几乎不动（实测 192 场算 61 秒、单场 46 秒，杀进程重开立刻恢复 60 场 0.8 秒）。
# 判据只看「同一批的单场耗时」：是最近好些批中位数的这么多倍，就认定它钝了，下一道题之前换一个新的。
HEAL_X = 20.0                                     # 单场耗时是平时的 20 倍以上
HEAL_MIN_PER = 0.20                               # 单场超过 0.2 秒才可能是「钝」（正常一批 0.005~0.02 秒一场）
HEAL_GAP = 600.0                                  # 两次换新之间至少隔 10 分钟（别把一个会周期性慢的批当病）
HEAL_KEEP = 20                                    # 记最近多少批「单场耗时」当中位数基线
# 模拟程序掉线自动重开（2026-12-22）：进程没了/连接被拒/一直不回答时，不再直接判整轮停下，
# 在模拟层自己换一个新的进程并重发热身，再把没算成的那一批接着算（限频，免得病态时反复重开）。
REVIVE_WINDOW = 600.0                            # 这么久以内最多重开几次
REVIVE_MAX = 6                                    # 这么多秒窗口里最多自动重开几次
REVIVE_PER_RUN = 2                                # 一次 run() 里最多自动重开几次（重开了还掉线就照旧报错）

class BattleStuck(Exception):
    """模拟程序报「这一场打不完」（battle stuck detected）：这一批别等了，把打不完的那一场摘掉再发。"""

    def __init__(self, info: dict[str, Any]):
        super().__init__(f"模拟程序说 {info.get('quest')} 这一场打不完（seed {info.get('seed')}）")
        self.info = info


@dataclass
class SimStatus:
    state: str = OFF
    reason: str = "还没启动"
    port: int = 0
    pid: int | None = None
    ready_seconds: float | None = None
    data_versions: list[str] = field(default_factory=list)
    cn_version: str = ""
    program: str = ""
    owner: bool = False                           # 是不是这个进程开的（是的话退出时要关）
    owner_pid: int = 0                            # 开它的那个进程（新龙娘pcr 的窗口或者单独跑的子程序）
    version: str = ""                             # PCRCalculator 的版本（例 2.11.1；认不出是空的）
    warm: str = ""                                # 热身过的账号数据和游戏数据（一样就不用再热身）


def cn_time_text(version: str) -> str:
    """202611302102 → 2026-11-30 21:02（右上角显示的国服数据更新时间）。"""
    v = str(version)
    return f"{v[0:4]}-{v[4:6]}-{v[6:8]} {v[8:10]}:{v[10:12]}" if CN_VERSION.match(v) else v


def default_cache_dir() -> Path:
    """模拟程序的数据缓存（它自己下载的游戏数据和资源）默认放在新龙娘pcr 自己的运行目录里，不和桌面版的混。"""
    return paths.runtime_dir() / "pcrcalc_data"


class Simulator:
    def __init__(self, cfg: dict[str, Any], log: Any = None, cache_path: Path | None = None, snapshot_dir: Path | None = None,
                 server_log: Path | None = None):
        """cache_path / snapshot_dir / server_log：结果缓存、游戏资料快照、模拟程序自己的输出放哪（自测时指到临时文件夹）。"""
        self.cfg = dict(cfg.get("sim") or {})
        self.log = log
        self._snapshot_dir = snapshot_dir or paths.PROJECT_ROOT / "data" / "gamedata"
        self._server_log = server_log
        self.status = SimStatus()
        self.server: Server | None = None
        self.cache = ResultCache(cache_path or paths.runtime_dir() / "sim_cache.sqlite")
        self.gamedata: GameData | None = None
        self.verified_maze_version = ""
        self._lock = threading.Lock()
        self._dl = {"fail_at": 0.0, "said": 0.0}      # 一局里面现下资源：从什么时候起一直下不成（0 = 没有）、上一句进度什么时候说的（几批共用）
        self._tl = threading.local()
        self._memo: dict[str, dict[str, Any]] = {}
        self._fp: dict[int, tuple[Account, str]] = {}
        self.sent = 0                                 # 实际发给模拟程序算了多少场（不算缓存里查到的）
        # 预算闸门（2026-12-07）：判断模块每道题设一次 cap(n)，真算了 n 场就不再发新的一批（缓存里查到的不算）
        self._cap_total: int | None = None
        self._cap_used = 0
        self.retried = 0                              # 一时没回答、重发以后通了的次数
        self.hits = 0                                 # 缓存里查到的场数
        self.busy_seconds = 0.0                       # 等模拟程序回答一共等了多久
        self._poisoned = 0                            # 模拟程序说打不完、记成「算不了」不再送它算的场数（见 run）
        self._net_watch: Any = None                   # 这一批的日志观察器（等超时时用来认「哪一场打不完」）
        self.net: NetWatch | None = None              # 最近一次热身时模拟程序下载资源的进度
        self.warm_failed = 0                          # 预热中未能取得有效结果的场数，含引擎拒绝
        self.warm_deferred: tuple[int, ...] = ()
        self.warm_recovered = 0
        self._warm_pid: int | None = None
        # ---- 自愈（见文件头上半段 HEAL_* 的注释）：记每批的单场耗时，钝了就换一个新的模拟程序
        self._per: list[float] = []                   # 最近好些批「每场算了几秒」（只记正常批，钝的那批不记）
        self._slow_per = 0.0                          # 最近一次被判「钝」的那批单场耗时
        self.needs_heal = False                       # 该换一个新的模拟程序了（等一个没人用它的时机）
        self.heals = 0                                # 这一次运行里换过几个（界面 / 日志用）
        self._healed_at = 0.0
        self._revive_lock = threading.Lock()         # 同一时间只让一处去重开（后台/当场共用同一个 Simulator）
        self._revives: list[float] = []               # 最近自动重开的时间戳（限频用）
        self.revives = 0                              # 这一次运行里自动重开过几次（日志用）
        self._in_warm = False                         # 正在 revive() 里做热身：run() 别再套娃重开

    # ---------------------------------------------------------------- 启动和关闭
    @property
    def state_file(self) -> Path:
        return paths.runtime_dir() / "sim_server.json"

    def start(self, tick: Callable[[float], None] | None = None, attach_only: bool = False) -> bool:
        """接上已经开着的模拟程序，没有就自己开一个（attach_only=True 时不自己开）。成功返回 True；
        不成功时 status 写明原因，游戏资料退回最新的快照。
        别的进程（新龙娘pcr 的窗口）开的模拟程序还在准备：等它准备好再接上，不另开、不动它。"""
        st = self._read_state()
        if st and int(st.get("owner_pid") or 0) not in (0, os.getpid()) and _pid_alive(int(st["owner_pid"])):
            return self._wait_other(tick)
        if self._attach():
            return True
        if attach_only:
            return self._off("模拟程序没开着", load_snapshot=True)
        info = find_exe(install.server_dir({"sim": self.cfg}))
        if self.cfg.get("command"):                   # 自测用：拿一个假的模拟程序代替
            cmd = [str(x) for x in self.cfg["command"]]
            info = ServerInfo(Path(cmd[-1]).parent, Path(cmd[-1]), "command:" + " ".join(cmd), cmd)
        if info is None:
            return self._off("没找到 PCRCalculator 的模拟程序（设置里的「模拟程序在哪」）", load_snapshot=True)
        _kill_leftover(self.state_file, info.exe)
        persistent = str(self.cfg.get("persistent_data_path") or default_cache_dir())
        Path(persistent).mkdir(parents=True, exist_ok=True)
        try:
            self.server = Server(info, "127.0.0.1", int(self.cfg.get("port") or 18200), self._server_log or paths.logs_dir() / "sim_server.log",
                                 version_data=self.cfg.get("version_data") or DEFAULT_VERSION_DATA, persistent_path=persistent)
            self.server.start()
            if not self.cfg.get("command"):
                from longniang_pcr.ops import perf
                perf.apply(self.server.proc.pid, self.cfg.get("startup_perf", "中"))
        except OSError as e:
            return self._off(f"模拟程序启动不了：{e}", load_snapshot=True)
        version = install.version_of(info.folder)
        self.status = SimStatus(PREPARING, "第一次要加载数据", self.server.port, self.server.proc.pid, program=info.identity, owner=True,
                                owner_pid=os.getpid(), version=version)
        self._write_state()
        if not self.server.wait_ready(float(self.cfg.get("ready_timeout") or 900), tick):
            why = "中途退出了" if not self.server.alive() else "等了太久还没准备好"
            tail, reason = self.server.log_tail(5), self.server.log_reason()
            self.stop()
            return self._off(f"模拟程序{why}。" + (f"它说：{reason}\n" if reason else "") +
                             f"日志最后几行（完整的在 logs\\sim_server.log）：\n{tail}", load_snapshot=True)
        versions = self.server.data_versions()
        cn = next((v for v in versions if CN_VERSION.match(v)), "")
        self.status = SimStatus(READY, "", self.server.port, self.server.proc.pid, self.server.ready_seconds, versions, cn,
                                info.identity, owner=True, owner_pid=os.getpid(), version=version)
        try:
            self.gamedata = self._load_gamedata(cn, persistent)
        except Exception as exc:
            self.stop()
            self.gamedata = None
            return self._off(f"国服数据检查失败，保留旧快照。{exc}", load_snapshot=False)
        self._write_state()
        self._say(f"模拟程序准备好了（{self.server.ready_seconds} 秒，国服数据 {cn_time_text(cn)}）")
        return True

    def _read_state(self) -> dict[str, Any] | None:
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
            if not isinstance(d, dict) or d.get("state") not in (PREPARING, READY, OFF):
                return None
            if any(v is not None and (type(v) is not int or v < 0 or v > 0xffffffff)
                   for v in (d.get("pid"), d.get("owner_pid"), d.get("port"))):
                return None
            if d["state"] in (PREPARING, READY) and (not d.get("pid") or not 1 <= (d.get("port") or 0) <= 65535):
                return None
            if d["state"] == READY:
                versions = d.get("data_versions")
                if not isinstance(versions, list) or any(not isinstance(v, str) for v in versions):
                    return None
                if not d.get("cn_version") or d["cn_version"] not in versions:
                    return None
            return d
        except (OSError, ValueError):
            return None

    def _wait_other(self, tick: Callable[[float], None] | None) -> bool:
        """别的进程开的模拟程序：在准备就等，好了就接上；那边没开成就照它写的原因说「没接模拟」。"""
        t0 = time.time()
        limit = float(self.cfg.get("ready_timeout") or 900)
        while time.time() - t0 < limit:
            d = self._read_state() or {}
            if d.get("state") == READY:
                if self._attach():
                    return True
                return self._off("新龙娘pcr 的窗口开着的模拟程序接不上", load_snapshot=True)
            if d.get("state") != PREPARING or not _pid_alive(int(d.get("owner_pid") or 0)):
                return self._off(str(d.get("reason") or "新龙娘pcr 的窗口那边的模拟程序没开成"), load_snapshot=True)
            if tick:
                tick(time.time() - t0)
            time.sleep(0.5)
        return self._off("等新龙娘pcr 的窗口那边的模拟程序准备好，等了太久", load_snapshot=True)

    def _attach(self) -> bool:
        """运行目录里记着一个开着的模拟程序、而且它能回答：接上去用。"""
        d = self._read_state()
        if not d or d.get("state") != READY or not d.get("port"):
            return False
        if not self.cfg.get("command"):
            import psutil
            info = find_exe(install.server_dir({"sim": self.cfg}))
            if not info or info.identity != d.get("program"):
                return False
            try:
                if not _same_server(psutil.Process(d["pid"]), info.exe, d["port"]):
                    return False
            except (psutil.Error, OSError, ValueError, IndexError):
                return False
        probe = Server.__new__(Server)
        probe.host, probe.port = "127.0.0.1", int(d["port"])
        if not port_in_use(probe.host, probe.port) or not Server.answers(probe):
            return False
        self.server = probe
        probe.proc = None
        self.status = SimStatus(READY, "", int(d["port"]), d.get("pid"), d.get("ready_seconds"), list(d.get("data_versions") or []),
                                str(d.get("cn_version") or ""), str(d.get("program") or ""), owner=False,
                                owner_pid=int(d.get("owner_pid") or 0), version=str(d.get("version") or ""), warm=str(d.get("warm") or ""))
        persistent = str(self.cfg.get("persistent_data_path") or default_cache_dir())
        try:
            self.gamedata = self._load_gamedata(self.status.cn_version, persistent)
        except Exception:
            self.server, self.gamedata = None, None
            self.status = SimStatus(OFF, "无法读取同版本国服库")
            raise
        if self.status.warm and not self.restore_warm(d, self.status.warm):
            self.status.warm = ""
            self.warm_failed, self.warm_deferred, self.warm_recovered = 0, (), 0
        self._say(f"接上了已经开着的模拟程序（端口 {self.status.port}，国服数据 {cn_time_text(self.status.cn_version)}）")
        return True

    def _write_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            from longniang_pcr.sim.snapshots import atomic_write
            atomic_write(self.state_file, json.dumps(asdict(self.status), ensure_ascii=False).encode("utf-8"))
        except OSError:
            pass

    def stop(self) -> None:
        """自己开的：关掉；接上去用的：只是不再用它。"""
        owner = self.status.owner
        if self.server is not None and owner:
            self.server.stop()
            try:
                if (self._read_state() or {}).get("pid") == self.status.pid:
                    self.state_file.unlink()
            except OSError:
                pass
        self.server = None
        if self.status.state != OFF:
            self.status = SimStatus(OFF, "已关闭")

    def close(self) -> None:
        self.stop()
        self.cache.close()

    @property
    def ready(self) -> bool:
        if self.status.state != READY or self.server is None:
            return False
        return self.server.alive() if self.status.owner else True

    def memory_mb(self) -> int | None:
        return memory_mb(int(self.status.pid)) if self.ready and self.status.pid else None

    def _off(self, reason: str, load_snapshot: bool) -> bool:
        mine = self.status.owner or not self._read_state()
        self.status = SimStatus(OFF, reason, owner_pid=os.getpid())
        if mine:
            self._write_state()                       # 写下原因：接着开的子程序照这个说，不再自己乱开
        if load_snapshot:
            self.gamedata = self._latest_snapshot()
        self._say(f"没接模拟：{reason}")
        return False

    # ---------------------------------------------------------------- 游戏资料
    def snapshot_dir(self) -> Path:
        return self._snapshot_dir

    def _load_gamedata(self, cn: str, persistent: str) -> GameData:
        from longniang_pcr.sim import maze_rules, snapshots
        self.verified_maze_version = ""
        data = snapshots.load(self.snapshot_dir(), Path(persistent), cn)
        if maze_rules.verified(Path(persistent), cn):
            self.verified_maze_version = cn
        else:
            self._say("没有核实同版国服的地图、计分和刷新规则，停用末列快判与末店货架早撤。")
        return data

    def _latest_snapshot(self) -> GameData | None:
        for snap in sorted(self.snapshot_dir().glob("cn_*.json"), reverse=True):
            try:
                return GameData.load(snap)
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return None

    # ---------------------------------------------------------------- 模拟
    def data_key(self) -> str:
        # 各数据文件并发加载，日志顺序不同也应命中同一份结果。
        return ",".join(sorted(self.status.data_versions))

    def account_fp(self, account: Account) -> str:
        """账号数据的指纹（训练数据记着它：账号变了，训练数据算过期）。"""
        return self._account_fp(account)

    def _account_fp(self, account: Account) -> str:
        """记着上一个账号对象的指纹。连那个对象一起记：只按 id() 记的话，旧对象被回收、新读进来的账号碰巧拿到同一个 id，
        就会拿到旧账号的指纹（界面每次重读 account.json 时就可能碰上）。"""
        got = self._fp.get(id(account))
        if got is not None and got[0] is account:
            return got[1]
        fp = hashlib.sha256(account.to_json().encode("utf-8")).hexdigest()[:16]
        self._fp = {id(account): (account, fp)}
        return fp

    def key(self, b: R.Battle, account: Account, hits: bool) -> str:
        """一场的缓存键：模拟程序身份 + 游戏数据版本 + 账号数据 + 这一仗。拼出来的请求只由这几样决定。"""
        text = f"{R.REQUEST_FORMAT}|{self.status.program}|{self.data_key()}|{self._account_fp(account)}|{int(hits)}|" \
               f"{b.quest}|{b.difficulty}|{sorted(b.team)}|{sorted(b.owned)}|{sorted(b.relics)}|{b.coins}|{b.seed}"
        lent = sorted(set(b.team) & set(b.borrowed))
        if lent:                                    # 上场的人里有借来的（按 NPC 版算）：和自己的那份算出来的不一样
            text += f"|lent{lent}"
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def run(self, battles: list[R.Battle], account: Account, deadline: float | None = None, chunk: int = 96,
            boss_hp: bool = False, use_cache: bool = True, store: bool = True,
            watch: Callable[[float], None] | None = None) -> list[R.Outcome | None]:
        """按顺序模拟一组战斗，返回同样顺序的结果。缓存里有的不算第二遍（use_cache=False 时都重算，体检用）。
        store=False：算出来的不写进缓存（训练用：几百万场，存了也用不上，只会把缓存文件撑大）。
        deadline（time.time() 的值）：到点就不再发新的一批，没算到的位置是 None。
        boss_hp：首领战要算主敌人剩多少血（请求里多要每一下命中的记录）。
        watch：热身用。给了就不按固定时限等回答，而是每秒调用一次 watch(这一批已经等了几秒)，由它决定要不要放弃（抛异常）。"""
        if not self.ready:
            if self._in_warm or not self.revive(account, battles[0].difficulty if battles else None, "没在运行"):
                raise SimDown(self.status.reason or "模拟程序没在运行")
        gd = self.gamedata
        if gd is None:
            raise SimDown("模拟程序没在运行（游戏数据还没加载）")
        version = (self.status.program, self.data_key())
        suspended = self.deferred_for(account)
        battles, rejected = prepare_batch(battles, UnitCoverage.read(gd, account, suspended))
        keys = ["" if i in rejected else self.key(b, account, boss_hp) for i, b in enumerate(battles)]
        out: list[R.Outcome | None] = [None] * len(battles)
        missing = []
        for i, k in enumerate(keys):
            if i in rejected:
                out[i] = R.Outcome(False, "暂不模拟该队，" + rejected[i], seed=battles[i].seed)
                continue
            got = self._memo.get(k) if use_cache else None
            if got is not None:
                out[i] = R.Outcome.from_dict(got)
            else:
                missing.append(i)
        if missing and use_cache:
            found = self.cache.get_many([keys[i] for i in missing])
            for i in missing:
                if keys[i] in found:
                    try:
                        out[i] = R.Outcome.from_dict(found[keys[i]])
                    except (KeyError, TypeError, ValueError):
                        continue
                    self._remember(keys[i], found[keys[i]])
        todo = [i for i, o in enumerate(out) if o is None]
        self.hits += len(battles) - len(todo) - len(rejected)
        self._tl.sent = 0                              # 这一次（这个线程）真发给模拟程序算了几场：判断模块按它量每秒算几场
        start, fails, base = 0, 0, max(1, int(chunk))
        revived = 0                                    # 这一次 run() 里已经自动重开过几次
        while start < len(todo):
            if deadline is not None and time.time() >= deadline:
                break
            part = todo[start:start + chunk]
            reqs = [R.build(battles[i], account, gd, hits=boss_hp) for i in part]
            allow = self._cap_take(len(part))             # 这道题的模拟场数用完了：剩下的位置留 None
            if allow <= 0:
                break                                     # 先拼请求再扣额度：拼请求抛异常时不白扣场数（评审 astra 提的）
            if allow < len(part):
                part = part[:allow]
                reqs = reqs[:allow]
            t0 = time.time()
            limit = min(MAX_BATCH_WAIT, max(MIN_LIMIT, 3.0 * len(part)))
            if fails:                                   # 上一批没回答：重试用更短的时限，真卡住的批别让它再等一遍长时限
                limit = min(limit, STUCK_WAIT)
            self._net_watch = None                      # 这一批自己的日志观察器（等超时时从它身上认出是哪一场打不完）
            try:
                answers = self._post(reqs, timeout=limit, watch=self._watch(watch, limit, len(part)))
            except (BattleStuck, TimeoutError) as e:
                info = e.info if isinstance(e, BattleStuck) else (
                    self._net_watch.stucks[-1] if self._net_watch is not None and self._net_watch.stucks else {})
                hit = self._stuck_here(battles, part, info) if info else []
                self._cap_back(len(part))                 # 这一批没算成：额度还回去
                if hit:
                    # 认得出是哪一场：把它记成「算不了」，这一批剩下的重发（这算有进展，不算失败）
                    self._poison(battles, hit, out, keys, store)
                    gone = set(hit)
                    todo = [i for i in todo if i not in gone]
                    fails, chunk = 0, base
                    continue
                fails += 1
                if fails > MAX_FAILS:
                    raise                                # 熔断要判在「单场跳过」之前：不然每一场都能把计数清零（评审 neon）
                if len(part) <= 1:
                    # 单场超时、日志里又没有证据说明是它打不完：不能写进缓存当成「永久坏场」（评审 astra：
                    # 服务排队、上一个请求还占着模拟程序、回包丢了，都会让健康的一场走到这里）。
                    # 这一场留空（judge 当「没算过」），下次还会再试；本轮接着算剩下的。fails 不清零（不清就不算进展）
                    gone = set(part)
                    todo = [i for i in todo if i not in gone]
                    self._say(f"（这一场 {limit:.0f} 秒没回答，日志里也没说是它打不完：这一场先记「没算成」，不算坏场）")
                    continue
                chunk = max(1, len(part) // 2)          # 认不出是哪一场：缩小批量再试（一路能缩到 1 场）
                self._say(f"（这一批 {len(part)} 场 {limit:.0f} 秒没回答（{e}），也认不出是哪一场：缩到 {chunk} 场一批再试）")
                continue
            except SimDown as e:
                # 模拟程序掉线（进程没了 / 连接被拒 / 一直不回答）：这一批没算成，额度还回去；
                # 换个新的模拟程序、热身好，再原样重发这一批（2026-12-22：以前这里直接冒到 judge 判整轮停下）。
                self._cap_back(len(part))
                if isinstance(e, (SimNet, SimBadReply)) or self._in_warm or revived >= REVIVE_PER_RUN:
                    raise
                if not self.revive(account, battles[part[0]].difficulty if part else None, "掉线", force=self.ready):
                    raise
                if (self.status.program, self.data_key()) != version:
                    raise SimDown("重连后模拟版本变化，已停止当前批次，避免混用旧结果")
                revived += 1
                gd = self.gamedata or gd
                # 重启后预热可能发现新的暂缓角色。只重新检查未发出的候选，保留已成功返回的结果。
                new = self.deferred_for(account)
                if set(new).difference(suspended):
                    remaining = todo[start:]
                    clean, errors = prepare_batch([battles[i] for i in remaining], UnitCoverage.read(gd, account, new))
                    todo[start:] = []
                    for j, i in enumerate(remaining):
                        if j in errors:
                            out[i] = R.Outcome(False, "暂不模拟该队，" + errors[j], seed=battles[i].seed)
                        else:
                            battles[i] = clean[j]
                            keys[i] = self.key(battles[i], account, boss_hp)
                            todo.append(i)
                suspended = new
                fails, chunk = 0, base
                continue
            if len(answers) != len(part):
                # 少回了几条：不能 zip 静默截断（那样游标跳过整批，没回答的永远算不到）
                self._cap_back(len(part))
                fails += 1
                if len(part) <= 1:
                    raise ValueError(f"模拟程序只回了 {len(answers)} 场，这一批发了 {len(part)} 场")
                chunk = max(1, len(part) // 2)
                self._say(f"（模拟程序只回了 {len(answers)} 场、发了 {len(part)} 场：缩到 {chunk} 场一批再试）")
                continue
            if watch is None:
                with self._lock:
                    self._dl["fail_at"] = 0.0               # 这一批算完回来了：模拟程序好好的，以前没下成的不再算着
            spent = time.time() - t0
            self.busy_seconds += spent
            self._note_batch(spent, len(part))            # 自愈：这一批算得快不快（钝了就下一道题前换新的）
            self._tl.sent += len(part)
            start += len(part)
            fails, chunk = 0, base
            fresh = {}
            for i, a in zip(part, answers):
                q = gd.quests[battles[i].quest]
                ids = (q.main.id, q.main.unit) if boss_hp else ()
                o = R.read(a, ids)
                out[i] = o
                if o.ok and store:
                    d = o.to_dict()
                    fresh[keys[i]] = d
                    self._remember(keys[i], d)
            if fresh:
                self.cache.put_many(fresh)
        return out

    def _stuck_only(self) -> Callable[[float], None]:
        """只看「battle stuck」的观察器：外部给了自己的 watch（热身）时也要保留这一条，
        不然那一批会干等满时限（评审 astra：传外部 watch 就把内部 stuck 检测整个换掉了）。"""
        net = NetWatch(self.server_log())
        self._net_watch = net

        def watch(waited: float) -> None:
            net.poll()
            if net.stucks:
                raise BattleStuck(net.stucks[-1])
        return watch

    def _watch(self, outer: Callable[[float], None] | None, limit: float, n: int) -> Callable[[float], None]:
        """这一批边等边看：没有外部 watch 就用自己的（下载进度 + 卡住 + 时限）；有的话两条都跑。"""
        if outer is None:
            return self._slow_watch(limit, n)
        inner = self._stuck_only()

        def both(waited: float) -> None:
            # 两条都要跑：outer 抛了也先看 stuck（不然「哪一场打不完」的证据漏掉），
            # inner 抛了也不能把 outer 的中止/熔断信号吞掉（评审 astra / neon 各说一半，这里两条都办）
            err: BaseException | None = None
            try:
                outer(waited)
            except BaseException as e:  # noqa: BLE001
                err = e
            try:
                inner(waited)
            finally:
                if err is not None:
                    raise err
        return both

    def _slow_watch(self, limit: float, n: int) -> Callable[[float], None]:
        """一局里面的模拟请求边等边看。回答得快（一秒以内）就什么也不做；等久了才看模拟程序自己的日志：
        - 在现下战斗资源（第一次用到的角色、敌人，热身没用到的）：照常等，等过 SLOW_SAY 秒起每隔 SLOW_SAY 秒往运行记录写一句下到哪了；
        - 从第一次没下成起 DL_STALL 秒一个也没下好、或者连着好几个文件都放弃了：抛 SimNet，说清楚连不上（以前就这么干等）；
        - 模拟程序自己说某一场打不完（battle stuck）：抛 BattleStuck，把那一场记成「算不了」（以前是干等 288 秒再整批重发）；
        - 没在下载、等过了原来的时限（limit）：抛 TimeoutError，交给 run() 缩批重试。"""
        net = NetWatch(self.server_log())                   # 从发这一批的时候看起（只是记一下日志现在多长）
        self._net_watch = net                               # 等超时了也从这个观察器身上认「哪一场打不完」
        st: dict[str, Any] = {"files": 0, "fails": 0}
        dl = self._dl                                       # 同一个模拟程序上的几批共用：从什么时候起一直下不成、上一句什么时候说的

        def watch(waited: float) -> None:
            now = time.time()
            net.poll()
            if net.stucks:                              # 模拟程序自己说某一场打不完：这一批不用再等（它会掐掉再继续，但我们这批已经没意义了）
                raise BattleStuck(net.stucks[-1])
            fails = net.tries_failed + net.gave_up
            with self._lock:
                if net.files > st["files"]:                 # 又下好了：不算卡住
                    st["files"], dl["fail_at"] = net.files, 0.0
                if fails > st["fails"]:
                    st["fails"] = fails
                    if not dl["fail_at"]:
                        dl["fail_at"] = now
                fail_at = dl["fail_at"]
            why = net.stuck()
            if why:
                raise SimNet(why)
            if fail_at and now - fail_at >= DL_STALL:
                raise SimNet(explain_stall(net.refused, net.cause or net.why, now - fail_at))
            loading = bool(net.files or fails) and net.quiet() < DL_MOVING
            if waited >= limit and not loading:
                raise TimeoutError(f"等了 {waited:.0f} 秒没回答")
            if loading and waited >= SLOW_SAY:
                with self._lock:
                    say = now - dl["said"] >= SLOW_SAY
                    if say:
                        dl["said"] = now
                if say:
                    self._say(f"（模拟程序在现下第一次用到的战斗资源，这一批 {n} 场等了 {waited:.0f} 秒：{net.brief()}）")
        return watch

    def sent_last(self) -> int:
        """这个线程上一次 run() 真发给模拟程序算了几场（缓存里查到的不算）。"""
        return int(getattr(self._tl, "sent", 0) or 0)

    # ---------------------------------------------------------------- 自愈（模拟程序变钝就换一个）
    @staticmethod
    def _median(xs: list[float]) -> float:
        s = sorted(xs)
        n = len(s)
        return 0.0 if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0)

    def slow_ratio(self) -> float:
        """最近一次被判「钝」的那批，单场耗时是平时（最近好些批的中位数）的几倍。"""
        with self._lock:
            base = self._median(self._per)
            return round(self._slow_per / base, 1) if base > 0 and self._slow_per > 0 else 0.0

    def _note_batch(self, seconds: float, n: int) -> None:
        """记一批算完了：单场耗时是平时几十倍就算「钝了」，标一个 needs_heal（真正换新在没人用的时候做）。
        只看相对值，所以同一批里有长有短、首领战比普通战慢，都不影响。"""
        if n <= 0 or seconds <= 0:
            return
        per = seconds / n
        with self._lock:
            base = self._median(self._per)
            if base > 0 and per > max(HEAL_MIN_PER, base * HEAL_X) and time.time() - self._healed_at >= HEAL_GAP:
                self._slow_per = per
                self.needs_heal = True
                self._say(f"（这一批 {n} 场算了 {seconds:.1f} 秒：单场 {per:.3f} 秒，是平时 {base:.3f} 秒的 {per / base:.0f} 倍"
                          "——模拟程序钝了，下一道题之前换一个新的）")
                return
            self._per.append(per)
            if len(self._per) > HEAL_KEEP:
                self._per.pop(0)

    def restart(self, why: str = "") -> bool:
        """换一个新的模拟程序：现在这个（谁的都算）关掉，重新开一个。返回 True = 换成了。
        换完要重新热身（调用方负责，见 judge.Judge.heal_sim）。"""
        pid = int(getattr(self.status, "pid", 0) or 0)
        self.stop()
        # 工作进程接管时，仅处理同一运行目录、程序路径和端口均匹配的服务器。
        state = self._read_state() or {}
        if pid and state.get("pid") == pid:
            info = find_exe(install.server_dir({"sim": self.cfg}))
            if not _kill_leftover(self.state_file, info.exe if info else None):
                self._say("无法确认旧进程的身份，已取消重启")
                return False
        time.sleep(1.0)                                   # 让端口松手
        ok = self.start()
        with self._lock:
            self.heals += 1
            self._healed_at = time.time()
            self._per.clear()
            self._slow_per = 0.0
            self.needs_heal = False
        if ok:
            self._say(f"换了一个新的模拟程序（{why or '变钝了'}，端口 {self.status.port}）")
        return ok

    def revive(self, account: Account | None = None, difficulty: int | None = None, why: str = "", force: bool = False) -> bool:
        """模拟程序掉线了：自动换一个新的、热身好，让调用方把没算成的那批接着算。返回 True = 现在能用了。
        限频（REVIVE_WINDOW 秒内最多 REVIVE_MAX 次）；正在热身（_in_warm）时不动，免得套娃。"""
        with self._revive_lock:
            if self.ready and not force:
                return True
            now = time.time()
            self._revives = [t for t in self._revives if now - t < REVIVE_WINDOW]
            if len(self._revives) >= REVIVE_MAX:
                self._say(f"（模拟程序{why or '掉线了'}，但最近 {REVIVE_WINDOW / 60:.0f} 分钟里已经自动重开 {len(self._revives)} 次了：不再自动重开）")
                return False
            self._revives.append(now)
            self._say(f"（模拟程序{why or '掉线了'}：自动重开一个，接着算）")
            try:
                ok = self.restart(f"掉线自动重开（{why}）" if why else "掉线自动重开")
            except Exception as e:                      # noqa: BLE001 —— 重开失败只当没救回来，原因照旧报
                self._say(f"（自动重开模拟程序失败：{e}）")
                return False
            if not ok:
                self._say(f"（自动重开模拟程序没成：{self.status.reason}）")
                return False
            with self._lock:
                self.revives += 1
            if account is not None:
                self._in_warm = True
                try:
                    self.warm_up(account, int(difficulty) if difficulty is not None else 5)
                except Exception as e:                  # noqa: BLE001 —— 热身失败不挡着：真用到时模拟程序会再下
                    self._say(f"（重开后的模拟程序热身没完成：{e}）")
                finally:
                    self._in_warm = False
            return self.ready

    # ---------------------------------------------------------------- 预算闸门
    def cap(self, battles: int | None) -> None:
        """这道题最多真算多少场：算到了，run() 就不再发新的一批（缓存里查到的免费，不算在内）。None = 不限。
        判断模块每道题进来时设一次、出去时清掉（judge.Judge._sim_cap）。"""
        with self._lock:
            self._cap_total = None if battles is None else max(0, int(battles))
            self._cap_used = 0

    def cap_left(self) -> int | None:
        with self._lock:
            if self._cap_total is None or self._in_warm:
                return None
            return max(0, self._cap_total - self._cap_used)

    def _poison(self, battles: list[R.Battle], hit: list[int], out: list[R.Outcome | None],
                keys: list[str], store: bool) -> None:
        """模拟程序打不完的那几场：记成「算不了」（以后连送都不送了），写进缓存，从这一批里摘掉接着算剩下的。"""
        fresh: dict[str, dict[str, Any]] = {}
        for i in hit:
            b = battles[i]
            d = R.Outcome(ok=False, message=f"模拟程序在 {b.quest} 这一关上卡死过一次，这场算不了", seed=b.seed).to_dict()
            out[i] = R.Outcome.from_dict(d)
            self._remember(keys[i], d)
            self._poisoned += 1
            fresh[keys[i]] = d
        if store and fresh:
            self.cache.put_many(fresh)
        self._say(f"（模拟程序说 {len(hit)} 场打不完（{battles[hit[0]].quest} 这一关），记下来以后不再送它算，接着算剩下的）")

    def _cap_back(self, n: int) -> None:
        """这一批没算成（模拟程序说某一场打不完、或者没回答）：把刚才扣的额度还回去。"""
        with self._lock:
            if self._cap_total is not None and not self._in_warm:
                self._cap_used = max(0, self._cap_used - int(n))

    def _stuck_here(self, battles: list[R.Battle], part: list[int], info: dict[str, Any]) -> list[int]:
        """模拟程序说的那一场打不完的，在这一批里排第几：关卡、种子、上场的五个人都对得上才算。"""
        team = tuple(int(x) for x in (info.get("team") or ()))
        if not team:                                  # 认不出上场的五个人：宁可整批缩小重试，也不乱认（会错杀同关同种子的别的队）
            return []
        qid, seed = int(info.get("quest") or 0), int(info.get("seed") or -1)
        out: list[int] = []
        for i in part:
            b = battles[i]
            if b.quest != qid or (seed >= 0 and int(b.seed) != seed):
                continue
            if team and set(team) != set(b.team):
                continue
            out.append(i)
        return out

    def _cap_take(self, n: int) -> int:
        """这一批放行几场：剩下的额度不够就只发前几场。"""
        with self._lock:
            if self._cap_total is None or self._in_warm:    # 重连后的资源预热不占用本次选队预算
                return n
            left = max(0, self._cap_total - self._cap_used)
            take = min(int(n), left)
            self._cap_used += take
            return take

    # ---------------------------------------------------------------- 热身
    def warm_key(self, account: Account) -> str:
        return f"{self.status.program}|{self.data_key()}|{self._account_fp(account)}"

    def deferred_for(self, account: Account) -> tuple[int, ...]:
        """只应用同一服务进程、程序、数据库与账号下的失败记录。"""
        if (self.warm_deferred and self._warm_pid == self.status.pid
                and self.status.warm == self.warm_key(account)):
            return self.warm_deferred
        return ()

    def warm_notice(self) -> str:
        text = f"预热有 {self.warm_failed} 场未返回有效结果。"
        if self.warm_deferred:
            text += "本次暂缓角色 " + "、".join(map(str, self.warm_deferred)) + "，重启模拟程序后重测。"
        elif self.net is not None and self.net.gave_up:
            text += "资源下载失败，使用时会重试。"
        else:
            text += "未定位到特定角色，保留原名单。"
        return text

    def restore_warm(self, st: dict, key: str) -> bool:
        """复用桌面窗口预热时的同一份检查结果。无效或过期的记录应重新检查。"""
        from .trial import MAX_GROUPS
        if (not key or st.get("warm") != key or st.get("port") != self.status.port
                or st.get("pid") != self.status.pid or not self.status.pid):
            return False
        failed, blocked = st.get("warm_failed", 0), st.get("warm_deferred", [])
        if (type(failed) is not int or not 0 <= failed <= 50000
                or not isinstance(blocked, list) or len(blocked) > MAX_GROUPS
                or any(type(u) is not int or u not in self.gamedata.units for u in blocked)
                or (blocked and not failed)):
            return False
        self.status.warm = key
        self._warm_pid = self.status.pid
        self.warm_failed, self.warm_deferred = failed, tuple(blocked)
        recovered = st.get("warm_recovered")
        self.warm_recovered = recovered if type(recovered) is int and 0 <= recovered <= 50000 else 0
        return True

    def warm_battles(self, account: Account, difficulty: int) -> list[R.Battle]:
        """热身用的战斗：账号里的角色（和黎明界能借来的角色）每五个一队打一场；这个难度会出现的每一关各打一场。
        模拟程序第一次用到一个角色、一个敌人时要读它的资源（这台电脑上第一次用还要从日服的服务器下载），
        热身一遍以后，判断模块的几秒钟时限才够用。"""
        gd = self.gamedata
        units = sorted(UnitCoverage.read(gd, account).usable)
        quests = [q.id for kind in ("normal", "extreme", "boss") for area in range(1, 6) for q in gd.quests_for(kind, area, difficulty)]
        if not units or not quests:
            return []
        teams = [tuple(units[i:i + 5]) for i in range(0, len(units), 5)]
        first = teams[0]
        out = [R.Battle(quests[-1], difficulty, t, t, (), 0, 666) for t in teams]
        out += [R.Battle(q, difficulty, first, first, (), 0, 666) for q in quests]
        return out

    def server_log(self) -> Path:
        """模拟程序自己的输出写在哪（接上别人开的那一个时，是同一个运行目录里的 logs/sim_server.log）。"""
        f = getattr(self.server, "log_file", None) if self.server is not None else None
        return Path(f) if f else (self._server_log or paths.logs_dir() / "sim_server.log")

    def warm_up(self, account: Account, difficulty: int, progress: Callable[[int, int], None] | None = None,
                stop: Callable[[], bool] | None = None) -> bool:
        """热身。已经用同样的账号数据和游戏数据热身过（这一个模拟程序）就跳过。返回 True = 热好了；中途停止返回 False。
        模拟程序退出了、连着好几个资源文件都下不成、很久没有一点动静：抛 SimDown，原因写在里面。

        第一次在这台电脑上用，资源要从日服的服务器现下，网络慢的时候一批要好几分钟（2026-12-04 的排查包：平均 2.3 秒一个文件，
        三百个角色要下一千多个）。所以不按固定时限等：只要模拟程序还在、日志还在动，就一直等，同时每秒调用一次 progress，
        下载的进度在 self.net（NetWatch：下了几个、多大、失败几次），界面和运行记录拿去报。
        下载失败会重试，未返回有效结果的场次记在 self.warm_failed。仅当交叉测试能确认错误跟随同一角色，
        才在当前服务和账号下暂缓选用，换账号、更新数据或重启服务后重新检查。"""
        if not self.ready:
            return False
        key = self.warm_key(account)
        st = self._read_state() or {}
        if self.restore_warm(st, key):
            return True
        self.warm_deferred, self._warm_pid, self.status.warm = (), None, ""
        battles = self.warm_battles(account, difficulty)
        net = NetWatch(self.server_log())
        self.net, self.warm_failed, self.warm_recovered = net, 0, 0
        done = 0
        checked = [time.time()]

        def watch(waited: float) -> None:
            if stop is not None and stop():
                raise _Stopped()
            net.poll()
            why = net.stuck()
            if why:
                raise SimDown(why)
            if time.time() - checked[0] >= 10:          # 模拟程序还在不在：十秒看一次
                checked[0] = time.time()
                if (self.status.owner and self.server is not None and not self.server.alive()) or \
                        not port_in_use("127.0.0.1", self.status.port):
                    self.status = SimStatus(OFF, "模拟程序中途退出了")
                    raise SimDown("模拟程序中途退出了（热身的时候）")
            if net.quiet() >= QUIET_LIMIT:
                raise SimDown(f"模拟程序 {net.quiet() / 60:.0f} 分钟没有一点动静：日志没有新内容，这一批热身（{waited:.0f} 秒）也没算完")
            if progress:
                progress(done, len(battles))

        outcomes: list[R.Outcome | None] = []

        def check_stop():
            if stop is not None and stop():
                raise _Stopped()

        def evaluate(part):
            check_stop()
            return self.run(part, account, use_cache=False, store=False, watch=watch)

        blocked = ()
        try:
            for i in range(0, len(battles), WARM_CHUNK):
                check_stop()
                part = battles[i:i + WARM_CHUNK]
                outcomes.extend(self.run(part, account, use_cache=False, watch=watch))
                done += len(part)
                if progress:
                    progress(done, len(battles))
            check_stop()
            net.poll()
            missing = [i for i, o in enumerate(outcomes) if o is None or not o.ok]
            # 个别首次加载时的失败先原样重试一次，成功后无需定位。整批错误和卡死不放大。
            if missing and (net.gave_up or (len(missing) <= WARM_CHUNK and not net.stucks and self.cap_left() is None)):
                retry = [i for i in missing if outcomes[i] is not None or net.gave_up]
                if retry:
                    got = self.run([battles[i] for i in retry], account, use_cache=False, watch=watch)
                    for i, outcome in zip(retry, got, strict=True):
                        outcomes[i] = outcome
                    net.poll()
            if missing and not (net.tries_failed or net.gave_up or net.stucks) and self.cap_left() is None:
                # 只有个别预热队出错时才交叉检查。超时、网络失败、整批异常都不据此排除角色。
                from .trial import isolate
                try:
                    blocked = isolate(battles, outcomes, evaluate)
                except TimeoutError:
                    blocked = ()
            check_stop()
        except _Stopped:
            return False
        net.poll()
        if net.tries_failed or net.gave_up or net.stucks:
            blocked = ()
        self.warm_failed = sum(o is None or not o.ok for o in outcomes)
        self.warm_recovered = len(missing) - self.warm_failed
        if self.warm_failed:
            for b, o in [(b, o) for b, o in zip(battles, outcomes) if o is None or not o.ok][:3]:
                detail = o.message if o else "未返回结果"
                self._say(f"预热未通过  关卡 {b.quest}  角色 {b.team}  {str(detail)[:150]}")
        self.warm_deferred = blocked
        self.status.warm = key
        self._warm_pid = self.status.pid
        st = self._read_state() or {}
        if (st.get("port") == self.status.port and st.get("pid") == self.status.pid
                and self.status.pid and st.get("state") == READY):
            st.update(warm=key, warm_failed=self.warm_failed, warm_recovered=self.warm_recovered, warm_deferred=list(blocked))
            try:
                from .snapshots import atomic_write
                atomic_write(self.state_file, json.dumps(st, ensure_ascii=False).encode("utf-8"))
            except OSError:
                pass
        return True

    def _remember(self, key: str, d: dict[str, Any]) -> None:
        if len(self._memo) >= MEMO_MAX:
            self._memo.clear()
        self._memo[key] = d

    def _post(self, body: list[dict[str, Any]], timeout: float,
              watch: Callable[[float], None] | None = None) -> list[dict[str, Any]]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        answers: Any = None
        err: Exception | None = None
        for i, wait in enumerate((0.0,) + RETRY_WAITS):
            if wait:                                   # 模拟程序一时没接（WinError 10060 之类）：隔一会儿再发同一批（模拟没有副作用，重发不碍事）
                if (self.status.owner and self.server is not None and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                    break                              # 程序已经不在了：不用再等，交给上面重新开
                time.sleep(wait)
            req = urllib.request.Request(f"http://127.0.0.1:{self.status.port}/simulate", data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                answers = _send(req, timeout) if watch is None else _send_watched(req, watch)
                err = None
                if i:
                    self.retried += 1
                    self._say(f"（模拟程序刚才一时没回答，隔了 {sum(RETRY_WAITS[:i]):.0f} 秒重发，通了）")
                break
            except TimeoutError:                       # 等超时了（模拟程序被某一场拖住）：不再原地重发同一批——交给上面缩批重试
                raise
            except ValueError as e:                    # 回答不是 JSON：重发也一样
                err = e
                break
            except (urllib.error.URLError, OSError) as e:
                err = e
        if err is not None:
            e = err
            if self.server is None or (self.status.owner and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                self.status = SimStatus(OFF, f"模拟程序中途退出了：{e}")
            raise SimDown(f"模拟程序没回答：{e}") from e
        if not isinstance(answers, list) or len(answers) != len(body):
            raise SimBadReply("模拟程序回答的条数和请求对不上")
        with self._lock:
            self.sent += len(body)
        return answers

    def _say(self, text: str) -> None:
        if self.log is not None:
            self.log.say(f"  {text}")


def _send(req: urllib.request.Request, timeout: float) -> Any:
    """发一批、等回答（连本机，不走代理）。"""
    with open_local(req, timeout=timeout) as r:
        return json.loads(r.read())


def _send_watched(req: urllib.request.Request, watch: Callable[[float], None]) -> Any:
    """发一批，边等边看：请求放在后台线程里等，这边每秒调用一次 watch(已经等了几秒)，它抛异常就不等了
    （那一批模拟程序还在算，算完的回答没人要，不碍事）。"""
    box: dict[str, Any] = {}
    done = threading.Event()

    def go() -> None:
        try:
            box["answers"] = _send(req, WATCHED_TIMEOUT)
        except BaseException as e:  # noqa: BLE001 —— 原样交给等的那一边
            box["error"] = e
        finally:
            done.set()
    threading.Thread(target=go, name="sim-post", daemon=True).start()
    t0 = time.time()
    while not done.wait(WATCH_EVERY):
        watch(time.time() - t0)
    if "error" in box:
        raise box["error"]
    return box["answers"]


class _Stopped(Exception):
    """热身时点了停止。"""


class SimDown(Exception):
    """模拟程序不能用（没启动、退出了、没回答）。"""


class SimNet(SimDown):
    """模拟程序本身没事，是它要现下的战斗资源下不下来（连不上日服的服务器、代理没开）：原因写在里面，照着说给人听。"""


class SimBadReply(SimDown):
    """模拟程序活着、也回答了，但回的条数和请求对不上（协议/版本不对）：重开进程救不了，别自动重开。"""


def gamedata_for_tools(cfg: dict[str, Any], log: Any = None) -> GameData | None:
    """只要游戏资料、不用模拟的子程序（扫描角色）：接上开着的模拟程序；没开着就用最新的快照；
    连快照都没有（第一次用）才自己开一次模拟程序把资料读出来，读完关掉。"""
    sim = Simulator(cfg, log)
    try:
        if sim.start(attach_only=True):
            return sim.gamedata
        if sim.gamedata is not None:
            return sim.gamedata
        sim.start()
        return sim.gamedata
    finally:
        sim.close()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259     # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return False


def _same_server(proc, expected: Path, port: int) -> bool:
    """进程路径和启动参数都匹配，才允许复用或回收工作区服务。"""
    cmd = proc.cmdline()
    return (Path(proc.exe()).resolve() == Path(expected).resolve() and "--server" in cmd
            and "--port" in cmd and cmd[cmd.index("--port")+1] == str(port)
            and "--host" in cmd and cmd[cmd.index("--host")+1] == "127.0.0.1")


def _kill_leftover(state_file: Path, expected: Path | None) -> bool:
    """失效的 PID 记录可能早已指向其他进程。只清理能核实身份的本地模拟进程。"""
    import psutil
    try:
        raw = state_file.read_bytes()
        d = json.loads(raw)
        pid, port = int(d.get("pid") or 0), int(d.get("port") or 0)
    except FileNotFoundError:
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    if pid > 0 and _pid_alive(pid):
        if expected is None or port <= 0:
            return False
        try:
            proc = psutil.Process(pid)
            if not _same_server(proc, expected, port):
                return False
            proc.terminate()
            proc.wait(10)
        except psutil.NoSuchProcess:
            pass
        except (psutil.Error, OSError, ValueError, IndexError):
            return False
    try:
        if state_file.read_bytes() != raw:
            return False
        state_file.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True
