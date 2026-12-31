"""把“找到模拟器并连上”这件事串起来：连接测试和录制工具共用。"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from longniang_pcr.ops.device import bluestacks, mumu, win32
from longniang_pcr.ops.device.adb import Adb
from longniang_pcr.ops.device.nemu_ipc import NemuIpc, call_with_timeout

GAME_HINT = re.compile(r"priconne|princessconnect", re.I)
DEFAULT_GAME = "com.bilibili.priconne"  # 公主连结国服（B 服）


@dataclass
class Target:
    install: mumu.MuMuInstall | bluestacks.BlueStacksInstall
    cli: Path | None
    adb: Adb
    index: int
    serial: str
    kind: str = "mumu"
    info: dict[str, Any] = field(default_factory=dict)
    all_infos: dict[int, dict[str, Any]] = field(default_factory=dict)
    android: str = ""
    sdk: int = 0
    size: tuple[int, int] = (0, 0)
    density: int = 0
    games: list[str] = field(default_factory=list)
    foreground: str = ""

    @property
    def game(self) -> str | None:
        for g in self.games:
            if g == DEFAULT_GAME:
                return g
        return self.games[0] if self.games else None

    @property
    def main_wnd(self) -> int | None:
        return win32.parse_hwnd(self.info.get("main_wnd"))

    @property
    def render_wnd(self) -> int | None:
        return win32.parse_hwnd(self.info.get("render_wnd"))


class DiscoverError(RuntimeError):
    pass


def _env_root() -> list[str]:
    v = os.environ.get("LNPCR_MUMU_ROOT")
    return [v] if v else []


# 命令行工具和配置文件都问不出端口时试的：MuMu 12 第一个实例是 16384，每多开一个加 32；7555 是老版本；5555 是安卓里面默认的
DEFAULT_PORTS = [16384 + 32 * i for i in range(8)] + [7555, 5555]
_REFUSED = re.compile(r"cannot connect|failed to connect|unable to connect|refused|10061|拒绝", re.I)


def _probe(ins: mumu.MuMuInstall) -> dict[str, Any]:
    """问一个 MuMu 安装的命令行工具：有哪些实例、哪些在运行。问不出来 infos 就是空的。"""
    infos: dict[int, dict[str, Any]] = {}
    cli = None
    raw = []
    for c in ins.cli:
        infos, text = mumu.instance_infos(c)
        raw.append({"cli": str(c), "output": text[:4000]})
        if infos:
            cli = c
            break
    running = {i: v for i, v in infos.items() if mumu.truthy(v.get("is_android_started")) or mumu.truthy(v.get("is_process_started"))}
    return {"ins": ins, "cli": cli, "infos": infos, "running": running, "raw": raw}


def _port_index(port: int) -> int:
    """按端口猜是第几个实例（16384 起每个加 32）；别的端口当成第一个。"""
    return (port - 16384) // 32 if port >= 16384 and (port - 16384) % 32 == 0 and port < 16384 + 32 * 64 else 0


def _find_bluestacks_target(rep: Any, extra_roots: list[str] | None = None) -> Target | None:
    """定位蓝叠模拟器并连上 ADB。没装蓝叠返回 None，装了但连不上抛 DiscoverError。"""
    env_bs = os.environ.get("LNPCR_BLUESTACKS_ROOT")
    extra = (extra_roots or []) + ([env_bs] if env_bs else [])
    installs, clues = bluestacks.find_installs(extra)
    rep.put("bluestacks_clues", clues)
    rep.put("bluestacks_installs", [i.to_dict() for i in installs])
    if not installs:
        return None
    usable = [i for i in installs if i.adb]
    if not usable:
        raise DiscoverError(f"在蓝叠目录 {installs[0].root} 里没找到 HD-Adb.exe / adb.exe")
    ins = usable[0]
    rep.ok(f"蓝叠安装目录：{ins.root}（线索：{'、'.join(dict.fromkeys(ins.sources))}）")
    if ins.version:
        rep.info(f"蓝叠版本：{ins.version}")
    rep.info(f"adb：{ins.adb[0]}")
    conf_info = bluestacks.parse_conf(ins.conf)
    rep.put("bluestacks_conf", conf_info)
    if conf_info.get("adb_enabled") is False:
        rep.warn("bluestacks.conf 显示「Android 调试桥（ADB）」未开启，请在蓝叠 设置 → 高级 中开启后重启模拟器")

    ports: list[int] = []
    for inst in conf_info.get("instances", {}).values():
        for k in ("status.adb_port", "adb_port"):
            p = inst.get(k)
            if isinstance(p, int) and 1024 < p < 65536 and p not in ports:
                ports.append(p)
    for p in (5555, 5565, 5575, 5585, 5595):
        if p not in ports:
            ports.append(p)

    adb = Adb(ins.adb[0])
    adb.start_server()
    chosen: Target | None = None
    tried = []
    for idx, port in enumerate(ports):
        serial = f"127.0.0.1:{port}"
        adb_i = Adb(ins.adb[0], serial)
        msg = adb_i.connect()
        refused = bool(_REFUSED.search(msg or ""))
        st = ""
        if not refused:
            for n in range(4):
                st = adb_i.state()
                if st.strip() == "device":
                    break
                if n == 1 and "offline" in st:
                    adb_i.text(["disconnect", serial], 10.0, use_serial=False)
                    msg = adb_i.connect()
                time.sleep(1.0)
        tried.append({"index": idx, "serial": serial, "connect": msg, "state": st, "refused": refused})
        if st.strip() != "device":
            continue
        rep.ok(f"ADB 已连上蓝叠 {serial}")
        adb_i.enable_local_capture()
        t = Target(install=ins, cli=None, adb=adb_i, index=idx, serial=serial, kind="bluestacks")
        _read_android(t)
        if chosen is None or (t.games and not chosen.games):
            chosen = t
        if chosen.games:
            break
    rep.put("adb_tried", tried)
    rep.put("adb_devices", adb.devices())
    if chosen is None:
        no_proc = not clues.get("processes")
        raise DiscoverError(
            "ADB 连不上蓝叠模拟器。"
            + ("没看到蓝叠进程（HD-Player.exe）——请先打开蓝叠模拟器。" if no_proc else "")
            + "请确认：① 蓝叠已完全启动；② 蓝叠「设置 → 高级 → Android 调试桥（ADB）」已开启并重启过模拟器。"
        )
    return chosen


def find_target(rep: Any, extra_roots: list[str] | None = None) -> Target:
    """指定品牌时不跨品牌接手游戏，自动时优先运行中的 MuMu。"""
    choice = os.environ.get("LNPCR_EMULATOR", "auto")
    if choice not in ("auto", "mumu", "bluestacks"):
        raise DiscoverError("未知的模拟器选择，请到练度页重新选择")
    if choice == "bluestacks":
        target = _find_bluestacks_target(rep, extra_roots)
        if target is None:
            raise DiscoverError("未发现指定的蓝叠模拟器，请检查安装目录")
        return target
    installs, clues = mumu.find_installs((extra_roots or []) + _env_root())
    rep.put("mumu_clues", clues)
    rep.put("mumu_installs", [i.to_dict() for i in installs])
    if not installs:
        if choice == "mumu":
            raise DiscoverError("未发现指定的 MuMu 模拟器，请检查安装目录")
        bs = _find_bluestacks_target(rep, extra_roots)
        if bs is not None:
            return bs
        names = ", ".join(sorted({p["name"] for p in clues.get("processes", []) if p.get("name")})) or "无"
        raise DiscoverError(f"没找到 MuMu 或蓝叠模拟器的安装目录（正在运行的相关进程：{names}）")
    usable = [i for i in installs if i.adb]
    if not usable:
        if choice == "auto":
            bs = _find_bluestacks_target(rep, extra_roots)
            if bs is not None:
                return bs
        raise DiscoverError(f"在 {installs[0].root} 里没找到 adb.exe")
    if len(installs) > 1:
        rep.warn("找到不止一个 MuMu 安装：" + "；".join(str(i.root) for i in installs) + "。挨个问一遍，用正在运行的那个")
    probes: list[dict[str, Any]] = []
    for i in usable:                                          # 排在前面的是有进程在运行的那个安装：它答得出“在运行”就不用再问别的了
        probes.append(_probe(i))
        if probes[-1]["running"]:
            break
    rep.put("mumu_info_raw", [x for p in probes for x in p["raw"]])
    pick = probes[-1] if probes[-1]["running"] else None
    if pick is None and all(p["infos"] for p in probes):      # 每个安装的命令行工具都答得上话，都说没有实例在运行
        for p in probes:
            for i, v in sorted(p["infos"].items()):
                rep.info(f"实例 {i}：{v.get('name', '')}　未启动　ADB {v.get('adb_host_ip', '-')}:{v.get('adb_port', '-')}")
        if choice == "auto":
            bs = _find_bluestacks_target(rep, extra_roots)
            if bs is not None:
                return bs
        raise DiscoverError("模拟器没有在运行。请先打开 MuMu、启动公主连结，再来跑一次")
    if pick is None:                                          # 没有哪个说得出“在运行”：用问不出东西的那个，按端口去试
        pick = next((p for p in probes if not p["infos"]), probes[0])
    ins, cli, infos, running = pick["ins"], pick["cli"], pick["infos"], pick["running"]
    rep.ok(f"MuMu 安装目录：{ins.root}（线索：{'、'.join(dict.fromkeys(ins.sources))}）")
    if ins.version:
        rep.info(f"注册表里登记的版本：{ins.version}")
    if ins.vms:
        rep.info("实例数据文件夹：" + "、".join(ins.vms))
    rep.info(f"adb：{ins.adb[0]}")
    if not ins.cli:
        rep.warn("没找到命令行工具（mumu-cli.exe / MuMuManager.exe），实例信息只能靠猜")
    elif cli is not None:
        rep.info(f"命令行工具：{cli}")
    rep.info("截图接口 DLL：" + ("、".join(str(d.relative_to(ins.root)) for d in ins.dlls) if ins.dlls else "没找到"))
    rep.put("mumu_infos", infos)
    for i, v in sorted(infos.items()):
        state = "运行中" if i in running else "未启动"
        rep.info(f"实例 {i}：{v.get('name', '')}　{state}　ADB {v.get('adb_host_ip', '-')}:{v.get('adb_port', '-')}")

    # ---- 该连哪个端口 ----
    candidates: list[tuple[int, str]] = []
    for i, v in sorted(running.items()):
        if v.get("adb_port"):
            candidates.append((i, f"{v.get('adb_host_ip') or '127.0.0.1'}:{v['adb_port']}"))
    guessed = not candidates
    if guessed:
        ports: dict[int, int] = {}
        for p in [pick] + [q for q in probes if q is not pick]:
            for i, port in mumu.config_ports(p["ins"].root).items():
                ports.setdefault(i, port)
        rep.put("mumu_config_ports", ports)
        candidates = [(i, f"127.0.0.1:{port}") for i, port in sorted(ports.items())]
        have = {sr for _i, sr in candidates}
        candidates += [(_port_index(port), f"127.0.0.1:{port}") for port in DEFAULT_PORTS if f"127.0.0.1:{port}" not in have]
        rep.warn("没从命令行工具拿到 ADB 端口，" + (f"先按 MuMu 配置文件里登记的端口试（{'、'.join(str(v) for _k, v in sorted(ports.items()))}），再" if ports else "改")
                 + "试 MuMu 常用的端口（16384 起、每多开一个加 32，还有 7555 / 5555）")

    # ---- ADB ----
    adb = Adb(ins.adb[0])
    adb.start_server()
    chosen: Target | None = None
    tried = []
    for idx, serial in candidates:
        adb_i = Adb(ins.adb[0], serial)
        msg = adb_i.connect()
        refused = bool(_REFUSED.search(msg or ""))
        st = ""
        if not refused:
            for n in range(4):  # 刚连上时偶尔会先显示 offline，等一下再看
                st = adb_i.state()
                if st.strip() == "device":
                    break
                if n == 1 and "offline" in st:           # 一直是 offline：断开重连一次（只动这一个地址，不碰别的设备）
                    adb_i.text(["disconnect", serial], 10.0, use_serial=False)
                    msg = adb_i.connect()
                time.sleep(1.0)
        tried.append({"index": idx, "serial": serial, "connect": msg, "state": st, "refused": refused})
        if st.strip() != "device":
            if not (guessed and refused):                # 挨个试端口时，“没人在听”的那些最后合起来说一句，不一条条刷屏
                rep.warn(f"ADB 连接 {serial}：{msg or '无输出'}（状态 {st or '未知'}）")
            continue
        rep.ok(f"ADB 已连上 {serial}")
        t = Target(install=ins, cli=cli, adb=adb_i, index=idx, serial=serial, info=infos.get(idx, {}), all_infos=infos)
        _read_android(t)
        if chosen is None or (t.games and not chosen.games):
            chosen = t
        if chosen.games:
            break
    rep.put("adb_tried", tried)
    rep.put("adb_devices", adb.devices())
    if chosen is None:
        dead = [x["serial"].rsplit(":", 1)[-1] for x in tried if x["refused"]]
        odd = [f"{x['serial'].rsplit(':', 1)[-1]}（{(x['state'] or x['connect'] or '没有回应').strip().splitlines()[0][:40]}）" for x in tried if not x["refused"]]
        what = "；".join(x for x in (("端口 " + "、".join(dead) + " 没有东西在听" if dead else ""), ("、".join(odd) if odd else "")) if x)
        no_proc = not clues.get("processes")
        raise DiscoverError(
            f"ADB 连不上模拟器（{what}）。"
            + ("没看到 MuMu 的进程——模拟器是不是没开？" if no_proc else "")
            + "常见原因：① MuMu 没开着，或者刚打开、安卓还没启动完；② 在 MuMu 设置里改了“ADB 调试”以后没有重启模拟器；"
              "③ 别的模拟器、手机助手自带的 adb 在抢，把它们关掉再试"
            + ("；④ 电脑上有不止一个 MuMu（" + "；".join(str(i.root) for i in installs) + "），这次用的是 " + str(ins.root) if len(installs) > 1 else ""))
    return chosen


def _read_android(t: Target) -> None:
    a = t.adb
    t.android = a.getprop("ro.build.version.release")
    try:
        t.sdk = int(a.getprop("ro.build.version.sdk") or 0)
    except ValueError:
        t.sdk = 0
    m = re.findall(r"(\d+)x(\d+)", a.shell("wm size"))
    if m:
        w, h = map(int, m[-1])
        t.size = (w, h)
    m2 = re.findall(r"(\d+)", a.shell("wm density"))
    if m2:
        t.density = int(m2[-1])
    pk = a.shell("pm list packages", 30.0)
    t.games = sorted({ln.split(":", 1)[1].strip() for ln in pk.splitlines() if ln.startswith("package:") and GAME_HINT.search(ln)})
    t.foreground = foreground_app(a)


def foreground_app(adb: Adb) -> str:
    """当前在最前面的应用（包名/Activity）。"""
    out = adb.shell("dumpsys activity activities | grep -E 'ResumedActivity'", 20.0)
    m = re.search(r"u\d+\s+([\w.]+/[\w.$]+)", out)
    if m:
        return m.group(1)
    out = adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'", 20.0)
    m = re.search(r"\s([\w.]+/[\w.$]+)[\s}]", out)
    return m.group(1) if m else ""


# ---------------------------------------------------------------- MuMu 截图接口


def nemu_candidates(t: Target) -> list[tuple[Path, Path]]:
    """(DLL, 传给 nemu_connect 的目录) 的尝试顺序：安卓版本对得上的 DLL 优先。"""
    major = (t.android or "").split(".")[0]

    def rank(p: Path) -> int:
        s = str(p).lower().replace("/", "\\")
        return 0 if major and f"\\{major}.0\\" in s else 1

    res = []
    for dll in sorted(t.install.dlls, key=rank):
        folders = [t.install.root]
        try:
            folders.append(dll.parents[2])
        except IndexError:
            pass
        seen = set()
        for f in folders:
            k = os.path.normcase(str(f))
            if k not in seen:
                seen.add(k)
                res.append((dll, f))
    return res


def open_nemu(t: Target, rep: Any) -> Any | None:
    """连上模拟器的触控/截图接口（MuMu 走 external_renderer_ipc.dll，蓝叠走 evdev 触控）。失败返回 None。"""
    if t.kind == "bluestacks":
        try:
            touch = bluestacks.BlueStacksTouch(t.adb, t.size).connect()
            rep.ok(f"蓝叠触控已就绪：{touch.dev_path}（X {touch.min_x}..{touch.max_x}，Y {touch.min_y}..{touch.max_y}）")
            rep.put("bluestacks_touch", {
                "device": touch.dev_path,
                "x": [touch.min_x, touch.max_x],
                "y": [touch.min_y, touch.max_y],
                "is_64bit": touch.is_64bit,
            })
            return touch
        except Exception as e:  # noqa: BLE001
            rep.warn(f"蓝叠触控初始化失败：{type(e).__name__}: {e}")
            rep.put("bluestacks_touch_error", f"{type(e).__name__}: {e}")
            return None
    attempts = []
    for dll, folder in nemu_candidates(t):
        rec: dict[str, Any] = {"dll": str(dll), "folder": str(folder), "index": t.index}
        attempts.append(rec)
        try:
            n = NemuIpc(dll).load()
            if not n.connect(folder, t.index):
                rec["result"] = "nemu_connect 返回 0（连接失败）"
                continue
            rec["handle"] = n.handle
            if t.game:
                try:
                    did = n.get_display_id(t.game)
                    rec["display_id_for_game"] = did
                    if did is not None and did >= 0:
                        n.display_id = did
                except Exception as e:  # noqa: BLE001
                    rec["display_id_error"] = f"{type(e).__name__}: {e}"
            try:
                call_with_timeout(n.resolution, 10.0)
            except Exception as e:  # noqa: BLE001
                rec["resolution_error"] = f"{type(e).__name__}: {e}"
                if n.display_id != 0:
                    n.display_id = 0
                    call_with_timeout(n.resolution, 10.0)
            rec["resolution"] = [n.width, n.height]
            rec["display_id_used"] = n.display_id
            call_with_timeout(n.capture, 10.0)  # 真截一张，确认这条路是通的（卡住也只等 10 秒）
            rec["result"] = "成功"
            rep.put("nemu_attempts", attempts)
            return n
        except Exception as e:  # noqa: BLE001
            rec["result"] = f"{type(e).__name__}: {e}"
    rep.put("nemu_attempts", attempts)
    return None


# ---------------------------------------------------------------- 统一的截图入口


class Grabber:
    """优先 MuMu 接口或蓝叠窗口，再试 ADB 原始帧和 PNG。"""

    def __init__(self, t: Target, nemu: Any | None):
        self.t = t
        self.nemu = nemu
        self.name = ""
        self.window_issue = ""
        self.window_backend = ""
        self.adb_source = None
        self._fn: Any = None
        self._win_grabber: bluestacks.BlueStacksWindowGrabber | None = None

    def _pick_window(self, restoring: bool) -> bool:
        """选定新来源前保留正在工作的 ADB，避免复核失败时把 PNG 换成不可用的原始流。"""
        old_adb = self._fn if restoring and self.name.startswith("ADB") else None
        adb = old_adb or self.t.adb.screencap_png
        primary = bluestacks.BlueStacksWindowGrabber(self.t.size, adb)
        errors = []
        for source in ("PrintWindow", "WGC"):
            candidate = None
            try:
                if source == "PrintWindow":
                    candidate = primary
                else:
                    # 仅在有正常窗口且与设备画面不符时尝试。权限、最小化等问题保留原提示。
                    if not primary.mismatch or not isinstance(primary.top_hwnd, int):
                        break
                    from .wgc import WgcGrabber
                    candidate = WgcGrabber(primary)
                ok = candidate.probe()
                if ok and restoring:
                    problem = bluestacks.confirm_window(candidate, adb)
                    if problem:
                        errors.append(f"{source} {problem}")
                        continue
                if not ok:
                    errors.append(f"{source} {candidate.issue or '窗口校验未通过'}")
                    continue
                self.close()
                self._win_grabber = candidate
                self.adb_source = old_adb
                self.name, self._fn = "蓝叠窗口截图", candidate.grab
                self.window_backend = source
                self.window_issue = ""
                return True
            except Exception as exc:
                errors.append(f"{source} {type(exc).__name__} {str(exc)[:120]}")
            finally:
                if candidate is not None and candidate is not self._win_grabber:
                    candidate.close()
        self.window_issue = "，".join(errors)
        return False

    def pick(self, rep: Any | None = None, *, window_only: bool = False) -> bool:
        options = []
        if self.nemu is not None and hasattr(self.nemu, "capture"):
            options.append(("MuMu 接口", self.nemu.capture))
        if self.t.kind == "bluestacks":
            if self._pick_window(window_only):
                if rep is not None:
                    rep.ok(f"蓝叠高速窗口截图已启用（{self.window_backend}，与 ADB 画面一致性 {self._win_grabber.similarity:.3f}）")
                return True
            if rep is not None:
                rep.warn(f"蓝叠高速截图不可用（{self.window_issue}），本次先用 ADB。")
            if window_only:
                return False
        options.append(("ADB 原始", self.t.adb.screencap_raw))
        options.append(("ADB PNG", self.t.adb.screencap_png))
        for name, fn in options:
            try:
                img = fn()
                if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
                    if name == "ADB 原始" and getattr(self.t.adb, "local_capture", False) is True:
                        name = "ADB 原始（本机直读）"
                    self.name, self._fn = name, fn
                    return True
            except Exception as e:  # noqa: BLE001
                if rep is not None:
                    rep.warn(f"截图方式「{name}」不可用：{type(e).__name__}: {e}")
        return False

    def grab(self) -> np.ndarray:
        img = self._fn()
        if self.name == "ADB 原始（本机直读）" and not self.t.adb.local_capture:
            self.name = "ADB 原始"
        return img

    def close(self) -> None:
        if self._win_grabber is not None:
            try:
                self._win_grabber.close()
            except Exception:
                pass
            self._win_grabber = None
        self.window_backend = ""


def bench(fn: Any, n: int, warmup: int = 1) -> tuple[list[float], Any]:
    """连续调用 n 次，返回每次耗时（毫秒）和最后一次的结果。"""
    out = None
    for _ in range(warmup):
        out = fn()
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        out = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return times, out


def stats(times: list[float]) -> dict[str, float]:
    if not times:
        return {}
    s = sorted(times)
    return {
        "n": len(s),
        "median": round(s[len(s) // 2], 2),
        "min": round(s[0], 2),
        "max": round(s[-1], 2),
        "p90": round(s[min(len(s) - 1, int(len(s) * 0.9))], 2),
    }
