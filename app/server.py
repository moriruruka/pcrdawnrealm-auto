r"""黎明界自动工具 · 新界面后端（app v1）

用法：
    <pcr项目>\.venv\Scripts\python.exe app\server.py [--port 0] [--root <pcr项目>] [--no-window]

- 只做三件事：把 web/ 三个文件发出去；把页面要的数据整理成契约里的 JSON；把功能脚本当子进程起停（复用项目里的 Launcher）。
- 一次性口令 t：页面从 location.search 拿到，之后每个 /api/* 请求都要带上，不对回 403。
- 关闭窗口 → 正在跑的功能先停、模拟程序跟着关，然后进程退出。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
WEB = APP_DIR / "web"
def _default_root() -> Path:
    """默认项目根：便携包 / 仓库里 app 的上一层就是项目根；开发环境可用环境变量 DAWNREALM_ROOT 指定。"""
    here = APP_DIR.parent
    if (here / "longniang_pcr").is_dir() or (here / "src" / "longniang_pcr").is_dir():
        return here
    env = os.environ.get("DAWNREALM_ROOT")
    if env and Path(env).is_dir():
        return Path(env)
    cwd = Path.cwd()
    if (cwd / "longniang_pcr").is_dir() or (cwd / "src" / "longniang_pcr").is_dir():
        return cwd
    return here


DEFAULT_ROOT = _default_root()
APP_TITLE = "黎明界"
WINDOW_SIZE = (1120, 760)
STOP_WAIT_S = 15.0
UI_TITLE = APP_TITLE + " · 自动工具"   # 工具窗口的标题（index.html 的 <title> 与 app.js 里设的 document.title 都是这个）
RELAUNCH_FLAGS = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

STATS_KIND = "dawnrealm-stats"      # 战绩记录导出文件的身份标记（导入时按它认）
STATS_FORMAT = 1                    # 导出格式版本（改动格式时 +1，导入认得老版本）
GUILD_KEEP = 60                     # 每个公会留最近这么多局（与引擎 GuildBook.KEEP 一致）
STAT_NAME = re.compile(r"^\d{8}-\d{6}_[a-zA-Z0-9_]+\.json$")     # logs/runs、logs/laps 下面记录文件名的开头

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def boot(src: Path):
    """把项目（src）放进 sys.path，拿出它的 Launcher / 窗口工具。"""
    tools = src / "tools"
    for p in (str(tools), str(src)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import gui as G  # noqa: E402  （gui.py 自己会把 src、src/tools 放进 sys.path）

    return G


def venv_python(root: Path) -> str:
    """项目自带的 venv（项目根 .venv）。找不到就用当前解释器。"""
    for base in (Path(root), Path(root).parent):
        for name in ("python.exe", "python"):
            p = base / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / name
            if p.is_file():
                return str(p)
    return sys.executable


def _s(v: Any, n: int = 0) -> str:
    return str(v or "")[:n] if n else str(v or "")


def _run_score(text: str) -> int | None:
    """一条运行记录里的得分。小结每一趟一行：打通了的那趟写「估分 X」（现在结算页读到的写真数也行），
    撤退的趟也可能有估分 —— 有打通的行就只认打通的行（取其中最大的），没有才取所有估分里最大的。"""
    cleared: list[int] = []
    others: list[int] = []
    for line in text.splitlines():
        for m in re.finditer(r"(?:估分|得分)\s*([0-9][0-9,]*)", line):
            try:
                val = int(m.group(1).replace(",", ""))
            except ValueError:
                continue
            (cleared if "打通了" in line else others).append(val)
    if cleared:
        return max(cleared)
    return max(others) if others else None


class App:
    """后台：Launcher + 一次性口令 + 窗口生命周期。"""

    def __init__(self, root: Path, port: int = 0, token: str = "", *, desktop: bool = False):
        self.desktop = desktop
        self.root = Path(root)
        self.src = self.root / "src" if (self.root / "src").is_dir() else self.root
        self.G = boot(self.src)
        worker = self.root / "runtime" / "python.exe"
        python = str(worker) if desktop and worker.is_file() else venv_python(self.root)
        self.launcher = self.G.Launcher(root=self.src, python=self.G.child_python(python))
        from longniang_pcr.ui.active_maze import Monitor
        self.monitor = Monitor(self.src)
        self.token = token or secrets.token_urlsafe(12)
        self.quit = threading.Event()
        self.restart = threading.Event()
        self.update_info: dict[str, Any] = {"state": "off", "version": "", "notes": ""}
        self.data_cache: dict[str, Any] = {"at": 0.0, "data": {}}
        # 外部运行（我在命令行 / 调试脚本里起的 maze）：界面照样显示进度、计时、输出。
        # 只读它写出来的 logs/laps/<局>/log.txt，不碰进程本身；停止按钮通过按 F12 生效。
        self.ext: dict[str, Any] = {"path": None, "lines": [], "base": 0}
        self.httpd = None
        if not desktop:
            self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
            self.httpd.daemon_threads = True

    # ---------------- 数据整理（契约 v1） ----------------
    def menu(self) -> dict[str, Any]:
        m = self.launcher.menu()
        specs = []
        for s in m.get("maze", {}).get("specs", []):
            specs.append({
                "key": s.get("key"), "label": s.get("label"), "kind": s.get("kind"),
                "default": s.get("default"), "remember": bool(s.get("remember", True)),
                "lo": int(s.get("lo") or 0), "hi": int(s.get("hi") or 0),
                "note": _s(s.get("note")), "group": _s(s.get("group")) or "main",
                "choices": list(s.get("choices") or []),
                "equiv": dict(s.get("equiv") or {}),
                "value": s.get("value"),
            })
        mz = m.get("maze", {})
        acc = m.get("accounts", {}) or {}
        rows = []
        for r in acc.get("list", []) or []:
            rows.append({"file": _s(r.get("file")), "name": _s(r.get("name")), "units": int(r.get("units") or 0),
                         "scanned": _s(r.get("updated")), "current": bool(r.get("current"))})
        sim = m.get("sim", {}) or {}
        return {
            "app": {"title": APP_TITLE, "version": _s(self.G.__dict__.get("__version__")) or "1.0.0"},
            "maze": {"ready": bool(mz.get("ready")), "title": _s(mz.get("title")) or "黎明界迷宫",
                     "desc": _s(mz.get("desc")), "specs": specs, "guilds": list(mz.get("guilds") or [])},
            "scan": list(m.get("scan") or []),
            "other": list(m.get("other") or []),
            "accounts": {"list": rows, "current": _s(acc.get("current")), "suggest": _s(acc.get("suggest")),
                         "name_max": int(acc.get("name_max") or 24),
                         "progress": acc.get("progress") or {"done": 0, "total": 0, "on": False}},
            "sim": self._sim(sim),
            "first_run": bool(m.get("first_run")),
            "devmode": bool(m.get("devmode")),
            "dev": m.get("dev"),
        }

    @staticmethod
    def _sim(s: dict[str, Any]) -> dict[str, Any]:
        s = s or {}
        return {"state": _s(s.get("state")) or "unknown", "text": _s(s.get("text")), "data": _s(s.get("cn")),
                "version": _s(s.get("have")), "busy": bool(s.get("job")), "missing": bool(s.get("missing")),
                "blocked": _s(s.get("blocked")), "memory_mb": s.get("memory_mb")}

    def state(self, since: int) -> dict[str, Any]:
        st = self.launcher.state(since)
        out = dict(st)
        if not self.desktop and not st.get("running"):
            ext = self._ext_state(since)
            if ext is not None:
                ext["sim"] = self._sim(st.get("sim") or {})
                return ext
        out["sim"] = self._sim(st.get("sim") or {})
        out["lines"] = [_s(x, 4000) for x in (st.get("lines") or [])]
        if self.desktop:
            self.monitor.poll(out, self.G.state_dir())
        return out

    # ---------------- 命令行起的运行：借 logs/laps 让界面也能看 ----------------
    def _lap_log(self) -> Path | None:
        """最近 15 秒还在写的 log.txt（有就是「有别的进程在跑迷宫」）。"""
        root = Path(self.src) / "logs" / "laps"
        if not root.is_dir():
            return None
        best: tuple[float, Path] | None = None
        try:
            dirs = list(root.iterdir())
        except OSError:
            return None
        for d in dirs:
            f = d / "log.txt"
            try:
                if not f.is_file():
                    continue
                m = f.stat().st_mtime
                if f.stat().st_size <= 0 or time.time() - m > 15.0:
                    continue
            except OSError:
                continue
            if best is None or m > best[0]:
                best = (m, f)
        return best[1] if best else None

    def _ext_sync(self) -> Path | None:
        f = self._lap_log()
        if f is None:
            self.ext = {"path": None, "lines": [], "base": 0}
            return None
        if self.ext.get("path") != str(f):
            self.ext = {"path": str(f), "lines": [], "base": 0}
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return f
        if len(lines) < int(self.ext.get("base") or 0) + len(self.ext["lines"]) // 2:
            # 文件被换掉了（同一局重开）：整份重来
            self.ext = {"path": str(f), "lines": [], "base": 0}
        if len(lines) != len(self.ext["lines"]):
            cut = max(0, len(lines) - 4000)
            self.ext["lines"] = lines[cut:]
            self.ext["base"] = cut
        return f

    def _ext_state(self, since: int) -> dict[str, Any] | None:
        f = self._ext_sync()
        if f is None:
            return None
        lines: list[str] = self.ext["lines"]
        base = int(self.ext.get("base") or 0)
        start = max(int(since or 0), base)
        tail = lines[start - base:] if start >= base else list(lines)
        doing = lines[-1].strip() if lines else ""
        try:
            secs = int(time.time() - f.parent.stat().st_ctime)
        except OSError:
            secs = 0
        return {"lines": [_s(x, 4000) for x in tail], "from": start, "next": base + len(lines),
                "tail": doing, "running": True, "facts": {}, "doing": doing, "asking": False, "why": "",
                "name": Path(f).parent.name, "key": "maze", "seconds": secs, "stop_asked": False,
                "last": "", "restart": False, "first": False, "external": True}

    @staticmethod
    def _press_stop_key() -> None:
        """按一下 F12（工具自己的全局停止键）。只发一次按下+抬起，不碰别的键。"""
        import ctypes  # noqa: PLC0415

        u = ctypes.windll.user32
        u.keybd_event(0x7B, 0, 0, 0)
        time.sleep(0.05)
        u.keybd_event(0x7B, 0, 2, 0)

    def stats(self) -> dict[str, Any]:
        st = self.launcher.stats()
        guilds = []
        for g in st.get("guilds", []) or []:
            guilds.append({"name": _s(g.get("guild")), "best": g.get("best"), "runs": int(g.get("runs") or 0),
                           "avg": g.get("avg"), "minutes": g.get("minutes"), "at": ""})
        runs = []
        for r in st.get("runs", []) or []:
            text = _s(r.get("text"))
            secs = r.get("seconds")
            if not isinstance(secs, (int, float)) or isinstance(secs, bool) or secs <= 0:
                secs = None
                m = re.search(r"用时\s*([0-9.]+)\s*分钟", text)
                if m:
                    secs = float(m.group(1)) * 60.0
            if secs is not None:
                secs = round(float(secs), 1)
            mins = round(secs / 60.0, 1) if secs is not None else None
            code = r.get("code")
            if isinstance(code, int) and not isinstance(code, bool):
                ok = code == 0
            else:
                ok = ("打完了" in text) if text else None
            runs.append({"at": _s(r.get("when")), "name": _s(r.get("title")), "head": _s(r.get("head")),
                         "text": text[:600], "seconds": secs, "minutes": mins, "ok": ok, "score": _run_score(text)})
        return {"guilds": guilds, "runs": runs}

    # ---------------- 战绩记录：导出 / 导入 / 重置 ----------------
    def _stat_files(self) -> tuple[Path, Path]:
        """战绩记录落在哪：data/learned/guilds.json（公会成绩原始记录）+ logs/runs/*.json（运行历史）。"""
        base = Path(self.src)
        return base / "data" / "learned" / "guilds.json", base / "logs" / "runs"

    def _guild_book(self) -> dict[str, list[dict[str, Any]]]:
        """guilds.json 的原始内容：{公会: [{t, score, minutes, result}, …]}。读不了就当空的。"""
        path, _ = self._stat_files()
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        runs = d.get("runs") if isinstance(d, dict) else None
        if not isinstance(runs, dict):
            return {}
        return {str(g): [r for r in rs if isinstance(r, dict)] for g, rs in runs.items() if isinstance(rs, list)}

    def stats_export(self) -> tuple[bytes, str]:
        """把战绩记录打成一个 JSON 文件交给浏览器下载（公会成绩的原始记录 + 运行历史）。"""
        _, runs_dir = self._stat_files()
        runs: list[dict[str, Any]] = []
        if runs_dir.is_dir():
            for f in sorted(runs_dir.glob("*.json")):
                if not STAT_NAME.match(f.name):
                    continue
                try:
                    rec = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(rec, dict):
                    runs.append(rec)
        payload = {"app": APP_TITLE, "kind": STATS_KIND, "format": STATS_FORMAT,
                   "exported": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "guilds": {"runs": self._guild_book()}, "runs": runs}
        name = "dawnrealm-stats-" + time.strftime("%Y%m%d-%H%M%S") + ".json"
        return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"), name

    def _stat_backup(self, tag: str) -> str:
        """动战绩记录之前先整份复制到 logs/stat-backups/<时间>-<tag>/。返回人看的相对路径（备份没成返回空串）。"""
        path, runs_dir = self._stat_files()
        base = Path(self.src) / "logs" / "stat-backups" / f"{time.strftime('%Y%m%d-%H%M%S')}-{tag}"
        folder, n = base, 2
        while folder.exists():                       # 同一秒里备份两次：不覆盖前一份
            folder, n = base.with_name(f"{base.name}-{n}"), n + 1
        try:
            if path.is_file():
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, folder / path.name)
            if runs_dir.is_dir():
                for f in runs_dir.glob("*.json"):
                    if not STAT_NAME.match(f.name):
                        continue
                    (folder / "runs").mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, folder / "runs" / f.name)
        except OSError:
            return ""
        return f"logs/stat-backups/{folder.name}" if folder.is_dir() else ""

    def _stats_busy(self) -> str:
        """正在跑一局时不许改战绩记录：那一局结束时会把手里那份旧成绩整份写回去。"""
        try:
            running = bool(self.launcher.state(0).get("running"))
        except Exception:  # noqa: BLE001
            running = False
        return "正在跑一局：等它停下再改战绩记录（不然这一局结束时会把旧成绩写回去）" if running else ""

    def _commit_stats(self, changes: dict[Path, bytes | None], tag: str, text: str) -> tuple[bool, str]:
        from longniang_pcr.sim.snapshots import atomic_write
        path, runs_dir = self._stat_files()
        try:
            has_old = path.is_file() or any(STAT_NAME.fullmatch(f.name) for f in runs_dir.glob("*.json"))
            backup = self._stat_backup(tag)
            if has_old and not backup:
                return False, "未能备份现有战绩，已取消操作。"
            before = {p: p.read_bytes() if p.exists() else None for p in changes}
        except OSError as exc:
            return False, f"读取原战绩失败，已取消操作。{exc}"
        applied = []
        suffix = f"  原记录已备份到 {backup}" if backup else ""
        try:
            for p, new in changes.items():
                if new == before[p]:
                    continue
                if new is None:
                    p.unlink()
                else:
                    atomic_write(p, new)
                applied.append(p)
        except OSError as exc:
            failed = []
            for p in reversed(applied):
                try:
                    if before[p] is None:
                        p.unlink(missing_ok=True)
                    else:
                        atomic_write(p, before[p])
                except OSError:
                    failed.append(p.name)
            status = "已回滚。" if not failed else "部分文件未能回滚，请从备份恢复。" + "、".join(failed)
            return False, f"写入战绩失败，{exc}。{status}" + suffix
        return True, text + suffix

    def stats_reset(self, body: dict[str, Any]) -> tuple[bool, str]:
        busy = self._stats_busy()
        if busy:
            return False, busy
        what = body.get("what")
        parts = what if isinstance(what, list) and what else ["guilds", "runs"]
        path, runs_dir = self._stat_files()
        changes: dict[Path, bytes | None] = {}
        done = []
        if "guilds" in parts:
            changes[path] = b'{"runs": {}}'
            done.append("公会成绩")
        if "runs" in parts:
            old = [p for p in runs_dir.glob("*.json") if STAT_NAME.fullmatch(p.name)]
            changes.update({f: None for f in old})
            done.append(f"运行历史 {len(old)} 条")
        if not done:
            return False, "请选择公会成绩或运行历史"
        return self._commit_stats(changes, "reset", "已清空" + "、".join(done))

    @staticmethod
    def _run_name(rec: dict[str, Any]) -> str | None:
        try:
            started = float(rec.get("started"))
            key = rec.get("key")
            if not isinstance(key, str) or not re.fullmatch("[0-9A-Za-z_]{1,64}", key):
                return None
            if not 0 < started < 253402300800:
                return None
            return f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(started))}_{key}.json"
        except (TypeError, ValueError, OSError, OverflowError):
            return None

    def stats_import(self, body: dict[str, Any]) -> tuple[bool, str]:
        """先预检所有记录。合并只加新记录，覆盖同时移除不在备份中的历史记录。"""
        busy = self._stats_busy()
        if busy:
            return False, busy
        data = body.get("data")
        if not isinstance(data, dict) or data.get("kind") != STATS_KIND:
            return False, "请使用本程序导出的战绩 JSON 文件。"
        if type(data.get("format")) is not int or not 1 <= data["format"] <= STATS_FORMAT:
            return False, "这份战绩的格式版本不受支持。"
        g = data.get("guilds")
        guilds = g.get("runs") if isinstance(g, dict) else None
        runs = data.get("runs")
        if not isinstance(guilds, dict) or not isinstance(runs, list):
            return False, "公会成绩或运行历史的格式不完整。"
        if not runs and not any(guilds.values()):
            return False, "这份文件没有可导入的记录。"
        replace = body.get("mode") == "replace"
        path, runs_dir = self._stat_files()
        changes: dict[Path, bytes | None] = {}
        if replace:
            changes.update({f: None for f in runs_dir.glob("*.json") if STAT_NAME.fullmatch(f.name)})
        def encode(obj):
            return json.dumps(obj, ensure_ascii=False, indent=1, allow_nan=False).encode("utf8")
        try:
            book = {} if replace else self._guild_book()
            if not replace and path.exists():
                existing = json.loads(path.read_text("utf8"))
                if not isinstance(existing, dict) or existing.get("runs") != book:
                    raise ValueError("现有公会记录有损坏，已保留原文件")
            count = n = 0
            for name, rows in guilds.items():
                if not isinstance(name, str) or not name.strip() or not isinstance(rows, list):
                    raise ValueError("公会名称或记录格式错误")
                have = book.setdefault(name, [])
                seen = {(r.get("t"), r.get("score"), r.get("result")) for r in have}
                added = False
                for r in rows:
                    if (not isinstance(r, dict) or not isinstance(r.get("t"), str)
                            or "score" not in r or "minutes" not in r or not isinstance(r.get("result"), str)
                            or (r["score"] is not None and (type(r["score"]) is not int or r["score"] < 0))
                            or (r["minutes"] is not None and (type(r["minutes"]) not in (int, float) or r["minutes"] < 0))):
                        raise ValueError(f"{name} 的成绩缺失或非法")
                    key = (r["t"], r["score"], r["result"])
                    if key not in seen:
                        seen.add(key)
                        have.append(r)
                        added = True
                if added:
                    have.sort(key=lambda r: r["t"])
                    del have[:-GUILD_KEEP]
                    count += 1
            if replace or count:
                changes[path] = encode({"runs": book})
            for r in runs:
                name = self._run_name(r) if isinstance(r, dict) else None
                if (not name or type(r.get("started")) not in (int, float)
                        or type(r.get("ended")) not in (int, float) or r["ended"] < r["started"]
                        or type(r.get("code")) is not int
                        or any(not isinstance(r.get(k), str) for k in ("title", "head", "text"))):
                    raise ValueError("运行历史有缺失字段、非法时间或错误类型")
                f = runs_dir / name
                if not replace and f.exists():
                    continue
                raw = encode(r)
                if changes.get(f) is not None:
                    if changes[f] != raw:
                        raise ValueError("同一时间的运行历史内容冲突")
                    continue
                changes[f] = raw
                n += 1
        except (OSError, ValueError, TypeError, OverflowError, KeyError) as exc:
            return False, f"战绩校验失败，未写入。{exc}"
        if not changes:
            return True, "没有新记录，已跳过重复项。"
        msg = "覆盖并导入" if replace else "已合并"
        return self._commit_stats(changes, "import", f"{msg}公会 {count} 家、运行历史 {n} 条。")

    def run(self, body: dict[str, Any]) -> tuple[bool, str]:
        from longniang_pcr.maze.options import RunOptions  # noqa: PLC0415  （项目里的唯一来源）

        key = _s(body.get("key"), 40) or "maze"
        opts = RunOptions.from_dict(body.get("opts") or {}) if body.get("opts") is not None else None
        return self.launcher.start(key, opts.to_dict() if opts else None, _s(body.get("account"), 60))

    def prefs(self, body: dict[str, Any]) -> tuple[bool, str]:
        """保存选项。

        护栏（用户踩过坑：设置被清空成默认值）：
        1. 空 payload / 非 dict 一律拒绝 —— 以前一个空 POST 就能把整份设置覆盖成默认值；
        2. 与已存的合并，而不是整份覆盖 —— 前端只发自己知道的那几项也不会丢别的；
        3. 公会排队不能从非空被改成空；
        4. 真的写盘时由 Launcher 留 .bak 并原子替换。
        """
        from longniang_pcr.maze.options import RunOptions  # noqa: PLC0415

        raw = body.get("maze")
        if not isinstance(raw, dict) or not raw:
            return False, "选项是空的，没有保存（不会拿默认值覆盖你已存的设置）"
        try:
            old = dict(self.launcher.load_prefs().get("maze") or {})
        except Exception:  # noqa: BLE001  读不到就当没有
            old = {}
        merged = {**old, **raw}
        if not merged.get("queue") and old.get("queue"):
            return False, "公会排队不能是空的，没有保存"
        try:
            opts = RunOptions.from_dict(merged)
            saved = opts.to_dict(remembered_only=True)
        except Exception as e:  # noqa: BLE001
            return False, f"选项格式不对，没有保存：{e}"
        try:
            self.launcher.save_prefs(opts)
        except Exception as e:  # noqa: BLE001
            return False, f"写盘失败：{e}"
        diff = [f"{k}={v}" for k, v in saved.items() if old.get(k) != v]
        return True, ("已保存：" + "、".join(diff)) if diff else "没有变化"

    def accounts(self, body: dict[str, Any]) -> tuple[bool, str]:
        ok, msg = self.launcher.account_op(body or {})
        return ok, msg

    def sim_op(self, op: str) -> tuple[bool, str, dict[str, Any]]:
        k = self.launcher.sim
        if op == "download":
            ok, msg = k.install_latest(sync=False)
        elif op == "sync":
            ok, msg = k.install_latest(sync=True)
        elif op == "restart":
            ok, msg = k.restart()
        elif op == "import":
            ok, msg = k.import_local()
        elif op == "import_open":
            ok, msg = k.open_import()
        elif op == "folder":
            ok, msg = self.open_sim_folder(k)
        elif op == "release":
            ok, msg = self.open_release(k)
        else:
            ok, msg = False, f"不认识的操作：{op}"
        return bool(ok), _s(msg), self._sim(k.info())

    @staticmethod
    def open_sim_folder(k: Any) -> tuple[bool, str]:
        """打开模拟程序（PCRCalculatorServer.exe）所在文件夹。以前这里错接成 use_folder("")，会清掉设置再重启模拟器。"""
        folder = _s((k.info() or {}).get("folder"))
        if not folder or not Path(folder).is_dir():
            return False, "模拟程序还没装好，没有程序目录可打开"
        try:
            os.startfile(str(folder))                      # noqa: S606 —— 打开资源管理器窗口
        except OSError as e:
            return False, f"打不开程序目录：{e}（它在 {folder}）"
        return True, f"已打开程序目录：{folder}"

    @staticmethod
    def open_release(k: Any) -> tuple[bool, str]:
        """在浏览器里打开 PCRCalculator 的 GitHub 发布页。"""
        page = ""
        try:
            page = _s((k.import_info() or {}).get("page"))
        except Exception:  # noqa: BLE001
            page = ""
        if not page:
            return False, "拿不到发布页地址"
        try:
            opened = webbrowser.open(page)
        except Exception as e:  # noqa: BLE001
            return False, f"打不开浏览器：{e}"
        if not opened:
            return False, f"没弹出浏览器，请手动打开：{page}"
        return True, f"已在浏览器打开发布页：{page}"

# ---------------------------------------------------------------- 数据版本（跟随上游）
    def data_tool(self) -> Path | None:
        """tools/sync_upstream.py 在哪（本工程 tools 优先）。"""
        for base in (APP_DIR.parent / "tools", Path(self.root) / "tools", Path(self.src) / "tools"):
            f = Path(base) / "sync_upstream.py"
            if f.is_file():
                return f
        return None

    def _run_tool(self, tool: Path, args: list[str], timeout: float):
        """跑 tools 里的脚本。子进程的 stdout 是管道 → Windows 下默认按 GBK 编，所以强制 UTF-8。"""
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        # urllib 读取已有的系统或进程代理配置。
        cmd = [self.launcher.python, "-X", "utf8", str(tool), "--src", str(self.src)] + list(args)
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def data_check(self, fresh: bool = False) -> dict[str, Any]:
        """上游事实数据有没有更新。走 GitHub API，网络慢时 40 秒超时，结果缓存 120 秒。"""
        tool = self.data_tool()
        if not tool:
            return {"available": False, "error": "找不到 tools/sync_upstream.py"}
        now = time.time()
        if not fresh and self.data_cache.get("data") and now - float(self.data_cache.get("at", 0)) < 120.0:
            return {"available": True, **self.data_cache["data"]}
        try:
            r = self._run_tool(tool, ["--check", "--json"], 90)
        except subprocess.TimeoutExpired:
            return {"available": True, "error": "查上游超时（90 秒），检查网络或虚拟网卡"}
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": f"{type(e).__name__}: {e}"}
        text = (r.stdout or "").strip()
        start = text.find("{")
        if r.returncode != 0 or start < 0:
            msg = (r.stderr or text or "查上游失败").strip().splitlines()
            why = msg[-1][:300] if msg else "查上游失败"
            return {"available": True, "error": f"{why}（rc={r.returncode}，len={len(text)}，{str(tool)}）"}
        try:
            rep = json.loads(text[start:])
        except json.JSONDecodeError as e:
            return {"available": True, "error": f"上游回答不是 JSON：{e}"}
        data = rep.get("data") or []
        behind = [d for d in data if d.get("state") in ("有更新", "本地缺")]
        out = {"tag": rep.get("tag", ""), "data": data, "behind": len(behind),
               "behind_paths": [d["path"] for d in behind],
               "code_drift": len(rep.get("code") or []), "code_total": rep.get("code_total", 0),
               "extra": rep.get("extra") or [], "at": time.strftime("%H:%M:%S")}
        self.data_cache = {"at": now, "data": out}
        return {"available": True, **out}

    def data_op(self, body: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        """op = apply（拉数据，自动备份 + 校验 + 失败回滚）/ derived（重建数据快照）。"""
        tool = self.data_tool()
        if not tool:
            return False, "找不到 tools/sync_upstream.py", {}
        if self.launcher.running() or self.launcher.sim.job:
            return False, "请等当前任务结束后再更新数据。", {}
        op = _s(body.get("op"))
        if op not in ("derived", "apply"):
            return False, "未知数据操作", {}
        args = ["--derived"] if op == "derived" else ["--apply", "--yes"]
        if op == "apply" and body.get("tag"):
            args.extend(["--tag", str(body["tag"])])
        try:
            r = self._run_tool(tool, args, 300)
        except subprocess.TimeoutExpired:
            return False, "跑超时了（300 秒）", self.data_check(fresh=True)
        lines = [l for l in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines() if l.strip()]
        tail = "；".join(lines[-3:])[:300] if lines else "（没输出）"
        ok = r.returncode == 0
        return ok, tail, self.data_check(fresh=True) if op == "apply" else {}

    def start_update_check(self) -> None:
        def work() -> None:
            try:
                self.update_info = {"state": "checking", "version": "", "notes": ""}
                info = self.G.check_new_version(self.src)
                newer = bool(info.get("newer"))
                self.update_info = {"state": "new" if newer else "latest",
                                    "version": _s(info.get("latest")), "notes": _s(info.get("notes"), 4000)}
            except Exception as e:  # noqa: BLE001
                self.update_info = {"state": "error", "version": "", "notes": f"{type(e).__name__}: {e}"}

        threading.Thread(target=work, name="update-check", daemon=True).start()

    # ---------------- HTTP ----------------
    def _handler(self):
        app = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:  # 不刷屏
                pass

            # -- 工具 --
            def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
                      extra: dict[str, str] | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def _json(self, obj: Any, code: int = 200) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

            def _body(self) -> dict[str, Any]:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return {}
                if n <= 0 or n > 4_000_000:
                    return {}
                try:
                    obj = json.loads(self.rfile.read(n).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return {}
                return obj if isinstance(obj, dict) else {}

            def _ok_token(self, q: dict[str, Any]) -> bool:
                t = q.get("t") or [""]
                return bool(t) and secrets.compare_digest(t[0], app.token)

            # -- GET --
            def do_GET(self) -> None:  # noqa: N802
                u = urllib.parse.urlsplit(self.path)
                path, q = u.path, urllib.parse.parse_qs(u.query)
                if path.startswith("/api/"):
                    if path == "/api/ping":
                        return self._json({"ok": True, "app": APP_TITLE, "token_ok": self._ok_token(q)})
                    if not self._ok_token(q):
                        return self._json({"error": "bad token"}, 403)
                    try:
                        if path == "/api/menu":
                            return self._json(app.menu())
                        if path == "/api/state":
                            return self._json(app.state(int((q.get("since") or ["0"])[0] or 0)))
                        if path == "/api/stats":
                            return self._json(app.stats())
                        if path == "/api/stats/export":
                            body_b, fname = app.stats_export()
                            return self._send(200, body_b, "application/json; charset=utf-8",
                                              {"Content-Disposition": f'attachment; filename="{fname}"'})
                        if path == "/api/update_info":
                            return self._json(app.update_info)
                        if path == "/api/data":
                            return self._json(app.data_check(fresh=(q.get("fresh") or ["0"])[0] == "1"))
                    except Exception as e:  # noqa: BLE001
                        return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
                    return self._json({"error": "no such endpoint"}, 404)
                return self._static(path, q)

            def _static(self, path: str, q: dict[str, Any]) -> None:
                name = "index.html" if path in ("/", "/index.html", "") else path.lstrip("/")
                if "/" in name or name.startswith("."):
                    return self._send(404, b"not found", "text/plain; charset=utf-8")
                f = (WEB / name)
                if not f.is_file():
                    return self._send(404, b"not found", "text/plain; charset=utf-8")
                data = f.read_bytes()
                if name == "index.html":
                    data = data.replace(b"__TOKEN__", app.token.encode()).replace(b"__APP_TITLE__", APP_TITLE.encode())
                ctype = MIME.get(f.suffix.lower()) or mimetypes.guess_type(name)[0] or "application/octet-stream"
                return self._send(200, data, ctype)

            # -- POST --
            def do_POST(self) -> None:  # noqa: N802
                u = urllib.parse.urlsplit(self.path)
                path, q = u.path, urllib.parse.parse_qs(u.query)
                body = self._body()
                if not path.startswith("/api/"):
                    return self._json({"error": "no such endpoint"}, 404)
                if not self._ok_token(q):
                    return self._json({"error": "bad token"}, 403)
                try:
                    if path == "/api/run":
                        ok, msg = app.run(body)
                        return self._json({"ok": ok, "msg": msg})
                    if path == "/api/stop":
                        if bool(app.launcher.state(0).get("running")):
                            ok, msg = app.launcher.stop(bool(body.get("force")))
                        else:
                            app._press_stop_key()   # 命令行起的运行：按一下工具自己的停止键
                            ok, msg = True, "已按下 F12 让它停（这一局不是界面起的，界面只能这样停它）"
                        return self._json({"ok": ok, "msg": msg})
                    if path == "/api/input":
                        ok, msg = app.launcher.send(_s(body.get("text"), 400))
                        return self._json({"ok": ok, "msg": msg})
                    if path == "/api/prefs":
                        ok, msg = app.prefs(body)
                        return self._json({"ok": ok, "msg": msg})
                    if path == "/api/stats/reset":
                        ok, msg = app.stats_reset(body)
                        return self._json({"ok": ok, "msg": msg, "stats": app.stats()})
                    if path == "/api/stats/import":
                        ok, msg = app.stats_import(body)
                        return self._json({"ok": ok, "msg": msg, "stats": app.stats()})
                    if path == "/api/accounts":
                        ok, msg = app.accounts(body)
                        return self._json({"ok": ok, "msg": msg, "accounts": app.menu()["accounts"]})
                    if path == "/api/first_skip":
                        ok, msg = app.launcher.skip_first()
                        return self._json({"ok": ok, "msg": msg})
                    if path == "/api/sim":
                        ok, msg, sim = app.sim_op(_s(body.get("op"), 20))
                        return self._json({"ok": ok, "msg": msg, "sim": sim})
                    if path == "/api/data":
                        ok, msg, rep = app.data_op(body)
                        return self._json({"ok": ok, "msg": msg, "data": rep})
                    if path == "/api/restart":
                        app.restart.set()
                        app.quit.set()
                        return self._json({"ok": True, "msg": ""})
                    if path == "/api/quit":
                        app.quit.set()
                        return self._json({"ok": True, "msg": ""})
                except Exception as e:  # noqa: BLE001
                    return self._json({"ok": False, "msg": f"{type(e).__name__}: {e}"}, 500)
                return self._json({"error": "no such endpoint"}, 404)

        return H

    def serve(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="app-http", daemon=True).start()

    def close(self, wait: float = STOP_WAIT_S) -> None:
        la = self.launcher
        if la.running():
            la.stop()
            t0 = time.time()
            while la.running() and time.time() - t0 < wait:
                time.sleep(0.1)
            if la.running() and la.job is not None:
                try:
                    la.job.proc.kill()
                except OSError:
                    pass
        try:
            la.sim.stop()
        except Exception:  # noqa: BLE001
            pass
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()

    def watch(self, ui_proc: Any = None, tick: float = 1.0) -> str:
        """等退出：只认「点了退出/重启」和「用户把工具自己的窗口关了」。
        ui_proc 是开窗口的那个 Edge/Chrome 进程（工具专用 profile）：它结束就是窗口关了。
        页面被浏览器挂起、窗口最小化、定时器降速都不算关——窗口还在。"""
        seen = False          # 窗口露过面没有（刚启动那几秒还没画出来，不算关）
        gone_at = 0.0
        try:
            while not self.quit.wait(tick):
                if ui_proc is not None and ui_proc.poll() is not None:
                    return "closed"
                if ui_alive(UI_TITLE):
                    seen = True
                    gone_at = 0.0
                elif seen:
                    if not gone_at:
                        gone_at = time.time()
                    elif time.time() - gone_at >= 4.0:
                        return "closed"
        except KeyboardInterrupt:
            return "interrupt"
        return "restart" if self.restart.is_set() else "quit"


def _say(text: str) -> None:
    """往控制台说一句。pythonw 下没有控制台（sys.stdout 是 None），静默跳过。"""
    try:
        if sys.stdout is None or sys.stdout.closed:
            return
        print(text, flush=True)
    except Exception:  # noqa: BLE001
        pass


def _ui_windows(title: str = UI_TITLE) -> list[Any]:
    """桌面上可见的、标题是 title 的 Edge/Chrome 窗口句柄（窗口类 Chrome_WidgetWin*）。非 Windows 回空表。"""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        api = ctypes.windll.user32
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found: list[Any] = []

        def each(hwnd: Any, _l: Any) -> bool:
            if api.IsWindowVisible(hwnd):
                cls = ctypes.create_unicode_buffer(80)
                api.GetClassNameW(hwnd, cls, 80)
                if cls.value.startswith("Chrome_WidgetWin"):
                    name = ctypes.create_unicode_buffer(300)
                    api.GetWindowTextW(hwnd, name, 300)
                    if name.value.strip() == title:
                        found.append(hwnd)
            return True

        api.EnumWindows(proto(each), 0)
        return found
    except Exception:  # noqa: BLE001
        return []


def ui_alive(title: str = UI_TITLE) -> bool:
    """工具窗口还在不在（最小化也算在）。"""
    return bool(_ui_windows(title))


def focus_ui_window(title: str = UI_TITLE) -> bool:
    """把已经开着的工具窗口叫到前面（最小化了先还原）。"""
    wins = _ui_windows(title)
    if not wins:
        return False
    try:
        import ctypes
        api = ctypes.windll.user32
        hwnd = wins[0]
        if api.IsIconic(hwnd):
            api.ShowWindow(hwnd, 9)
        api.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001
        pass
    return True


def _ui_lock_path(G: Any) -> Path:
    """单实例登记文件（放在运行目录里）。"""
    try:
        return Path(G.paths.runtime_dir()) / "ui-app.json"
    except Exception:  # noqa: BLE001
        base = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "xinlongniang-pcr"
        return base / "ui-app.json"


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259   # STILL_ACTIVE
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _running_ui(lock: Path) -> dict[str, Any] | None:
    """已经有一个界面在跑就返回它登记的信息；登记过期（进程没了 / 端口不应答）返回 None。"""
    try:
        info = json.loads(lock.read_text(encoding="utf-8"))
        pid, port, token = int(info.get("pid") or 0), int(info.get("port") or 0), str(info.get("token") or "")
    except (OSError, ValueError, TypeError):
        return None
    if pid <= 0 or port <= 0 or pid == os.getpid() or not _pid_alive(pid):
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            if r.status != 200:
                return None
    except Exception:  # noqa: BLE001
        return None
    return {"pid": pid, "port": port, "token": token}


def _drop_lock(lock: Path, pid: int | None = None) -> None:
    try:
        info = json.loads(lock.read_text(encoding="utf-8"))
        if pid is None or int(info.get("pid") or 0) == pid:
            lock.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        pass


def _note(lock: Path, text: str) -> None:
    """界面进程的起止记一行（pythonw 没有控制台，以后查「怎么自己关了」有据可查）。"""
    try:
        with open(lock.parent / "ui-app.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + text + "\n")
    except OSError:
        pass


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def close_ui_window(G: Any, wait: float = 5.0) -> None:
    """关掉本工具开的那扇 Edge / Chrome 应用窗口：只认命令行里带专用 profile（ui-browser）的浏览器进程。"""
    if sys.platform != "win32":
        return
    try:
        prof = str(G.browser_profile())
    except Exception:  # noqa: BLE001
        return
    ps = ("$p = '" + prof.replace("'", "''") + "'; "
          "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'msedge.exe' -or $_.Name -eq 'chrome.exe') "
          "-and $_.CommandLine -and $_.CommandLine.Contains($p) } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=20, creationflags=flags)
    except Exception:  # noqa: BLE001
        return
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(0.15)
        try:
            chk = "$p = '" + prof.replace("'", "''") + "'; "
            chk += ("@(Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'msedge.exe' -or $_.Name -eq 'chrome.exe') "
                    "-and $_.CommandLine -and $_.CommandLine.Contains($p) }).Count")
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", chk],
                               capture_output=True, text=True, timeout=15, creationflags=flags)
            if (r.stdout or "").strip() == "0":
                return
        except Exception:  # noqa: BLE001
            return


def relaunch_command(app: "App", a: argparse.Namespace) -> list[str]:
    """重启用的命令行：端口和口令沿用旧的，窗口地址和口令不变，重新开窗就能直接连上。"""
    cmd = [sys.executable]
    if not getattr(sys, "frozen", False):
        cmd += ["-X", "utf8", str(Path(__file__).resolve())]
    cmd += ["--root", str(app.root), "--port", str(app.httpd.server_address[1]), "--token", app.token,
            "--window", str(a.window[0]), str(a.window[1])]
    if a.no_window:
        cmd.append("--no-window")
    return cmd


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="黎明界自动工具 · 界面")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--token", default="", help="沿用旧进程的口令（重启时用）")
    ap.add_argument("--no-window", action="store_true", help="只起接口，不开窗口（自测、验收用）")
    ap.add_argument("--window", nargs=2, type=int, default=list(WINDOW_SIZE))
    a = ap.parse_args(argv)
    # 单实例：已经有界面在跑时只把那个窗口叫到前面，不再起第二个（两个实例会互相换掉模拟器）。
    # 重启自己时带了 --token，不走这一步。
    src = Path(a.root) / "src" if (Path(a.root) / "src").is_dir() else Path(a.root)
    if not a.no_window and not a.token:
        try:
            lock = _ui_lock_path(boot(src))
        except Exception:  # noqa: BLE001
            lock = None
        if lock is not None:
            old = _running_ui(lock)
            if old is not None:
                if focus_ui_window(UI_TITLE):
                    _say(f"  已经在运行（端口 {old['port']}），窗口叫到前面了")
                else:
                    _say(f"  已经在运行（端口 {old['port']}）")
                return 0
    app = App(Path(a.root), a.port or free_port(), token=a.token or "")
    app.serve()
    port = app.httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/?t={app.token}"
    _say(f"  界面地址：{url}")
    lock = _ui_lock_path(app.G)
    if not a.no_window:
        try:
            lock.write_text(json.dumps({"pid": os.getpid(), "port": port, "token": app.token}), encoding="utf-8")
        except OSError:
            pass
        _note(lock, f"启动 pid={os.getpid()} port={port}")
    try:
        app.launcher.sim.start_async()
    except Exception as e:  # noqa: BLE001
        _say(f"  模拟程序没能预热：{e}")
    app.start_update_check()
    if a.no_window:
        try:
            while not app.quit.wait(1.0):
                pass
        except KeyboardInterrupt:
            pass
        app.close()
        return 0
    win: list[Any] = []          # 开窗口的那个浏览器进程（关窗口 = 它结束）
    hint = app.G.open_window(url, tuple(a.window), hold=win)
    if hint:
        _say(f"  {hint}")
    why = app.watch(win[0] if win else None)
    _say(f"  退出（{why}）")
    app.close()
    close_ui_window(app.G)
    if not a.no_window:
        _note(lock, f"退出（{why}） pid={os.getpid()}")
        _drop_lock(lock, os.getpid())
    if why == "restart":
        cmd = relaunch_command(app, a)
        try:
            subprocess.Popen(cmd, cwd=str(APP_DIR.parent), close_fds=True, creationflags=RELAUNCH_FLAGS)  # noqa: S603
        except OSError as e:
            _say(f"  没能重新启动自己：{e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
