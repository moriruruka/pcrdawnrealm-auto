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
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
WEB = APP_DIR / "web"


def _guess_root() -> Path:
    """找引擎所在的项目根。优先级：环境变量 → 打包后的 exe 目录 → app/ 的上一级 → 当前目录 → 老的开发路径。

    仓库布局里 app/ 就坐在引擎根下面（同级有 tools/gui.py、longniang_pcr/），所以上一级一般就够；
    打包成 exe 之后 __file__ 在临时目录里，得看 sys.executable 那一层。
    """
    env = os.environ.get("LNPCR_ROOT")
    if env:
        return Path(env)
    bases: list[Path] = []
    if getattr(sys, "frozen", False):
        bases.append(Path(sys.executable).resolve().parent)
    bases.append(APP_DIR.parent)
    bases.append(Path.cwd())
    for base in bases:
        if (base / "tools" / "gui.py").is_file() or (base / "longniang_pcr").is_dir():
            return base
    legacy = Path(r"D:\ProgramFiles\AGY\pcr-dawnrealm")
    if legacy.is_dir():
        return legacy
    return bases[0] if bases else APP_DIR.parent


DEFAULT_ROOT = _guess_root()
APP_TITLE = "黎明界"
WINDOW_SIZE = (1120, 760)
STOP_WAIT_S = 15.0
SILENT_S = 180.0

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
    """找跑引擎脚本的解释器：便携包里的 runtime\python.exe → 项目根 .venv → 当前解释器。

    便携包（Release 里那个 exe 包）把 Python 放在 runtime\ 下，子进程（maze、扫描、判断）
    用它跑；源码运行时用项目自己的 .venv；都没有就退回当前解释器。
    """
    win = sys.platform == "win32"
    for base in (Path(root), Path(root).parent):
        for name in ("python.exe", "python"):
            p = base / "runtime" / ("Scripts" if win and (base / "runtime" / "Scripts" / name).is_file() else "") / name
            if p.is_file():
                return str(p)
            p = base / ".venv" / ("Scripts" if win else "bin") / name
            if p.is_file():
                return str(p)
    return sys.executable


def _s(v: Any, n: int = 0) -> str:
    return str(v or "")[:n] if n else str(v or "")


def load_net_guard(root: Path):
    """把 tools/net_guard.py 拿进来（虚拟网卡绕行）；拿不到就给 None，界面照常用。

    三个地方都找：本工程自己的 tools/（net_guard 就住在这一层）、pcr 项目根 tools/、
    pcr 项目 src/tools/ —— 用户可能把 app/ 挪进 pcr 项目里跑。
    """
    for base in (APP_DIR.parent / "tools", Path(root) / "tools", Path(root) / "src" / "tools"):
        if (base / "net_guard.py").is_file():
            p = str(base)
            if p not in sys.path:
                sys.path.insert(0, p)
            try:
                import net_guard  # noqa: PLC0415

                return net_guard
            except Exception:  # noqa: BLE001
                return None
    return None


class App:
    """后台：Launcher + 一次性口令 + 窗口生命周期。"""

    def __init__(self, root: Path, port: int = 0):
        self.root = Path(root)
        self.src = self.root / "src" if (self.root / "src").is_dir() else self.root
        self.G = boot(self.src)
        self.launcher = self.G.Launcher(root=self.src, python=self.G.child_python(venv_python(self.root)))
        self.token = secrets.token_urlsafe(12)
        self.quit = threading.Event()
        self.last_poll = time.time()
        self.bye = 0.0
        self.update_info: dict[str, Any] = {"state": "off", "version": "", "notes": ""}
        # 网络只读体检：net_guard 只读，绝不改 iKuuu / 网卡 / 路由（iKuuu 是刚需）
        self.ng = load_net_guard(self.root)
        self.net_cache: dict[str, Any] = {"at": 0.0, "data": {}}
        self.data_cache: dict[str, Any] = {"at": 0.0, "data": {}}
        # 外部运行（我在命令行 / 调试脚本里起的 maze）：界面照样显示进度、计时、输出。
        # 只读它写出来的 logs/laps/<局>/log.txt，不碰进程本身；停止按钮通过按 F12 生效。
        self.ext: dict[str, Any] = {"path": None, "lines": [], "base": 0}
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
        if not st.get("running"):
            ext = self._ext_state(since)
            if ext is not None:
                ext["sim"] = self._sim(st.get("sim") or {})
                return ext
        out["sim"] = self._sim(st.get("sim") or {})
        out["lines"] = [_s(x, 4000) for x in (st.get("lines") or [])]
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
            mins = None
            m = re.search(r"用时\s*([0-9.]+)\s*分钟", text)
            if m:
                mins = round(float(m.group(1)), 1)
            score = None
            m2 = re.search(r"估分\s*([0-9,]+)", text)
            if m2:
                score = int(m2.group(1).replace(",", ""))
            runs.append({"at": _s(r.get("when")), "name": _s(r.get("title")), "head": _s(r.get("head")),
                         "text": text[:600], "minutes": mins, "ok": ("打完了" in text) if text else None, "score": score})
        return {"guilds": guilds, "runs": runs}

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
            ok, msg = k.use_folder("")
        else:
            ok, msg = True, ""
        return bool(ok), _s(msg), self._sim(k.info())

    def net_status(self, fresh: bool = False, probe: bool = True) -> dict[str, Any]:
        """看游戏现在走不走隧道。PowerShell 要 ~1 秒，缓存 20 秒。"""
        if not self.ng:
            return {"available": False, "error": "找不到 tools/net_guard.py", "status": {}, "readonly": True}
        now = time.time()
        if not fresh and self.net_cache["data"] and now - float(self.net_cache["at"]) < 20.0:
            return {"available": True, "status": self.net_cache["data"], "readonly": True}
        try:
            st = self.ng.status(probe_rtt=probe)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": f"{type(e).__name__}: {e}", "status": {}, "readonly": True}
        self.net_cache = {"at": now, "data": st}
        return {"available": True, "status": st, "readonly": True}

    def net_op(self, op: str) -> tuple[bool, str, dict[str, Any]]:
        """只体检，不动手。**没有任何会改 iKuuu / 网卡 / 路由的分支**（iKuuu 是刚需）。

        op 只认 "probe"（= 强刷一次检测）。别的值一律当 probe，绝不执行副作用。
        """
        if not self.ng:
            return False, "找不到 tools/net_guard.py", {}
        st = self.net_status(fresh=True).get("status") or {}
        return True, "已重新检测（只读，不会改动 iKuuu 或网卡）", st

# ---------------------------------------------------------------- 数据版本（跟随上游）
    def data_tool(self) -> Path | None:
        """tools/sync_upstream.py 在哪（本工程 tools 优先）。"""
        for base in (APP_DIR.parent / "tools", Path(self.root) / "tools", Path(self.src) / "tools"):
            f = Path(base) / "sync_upstream.py"
            if f.is_file():
                return f
        return None

    @staticmethod
    def _local_proxy() -> str:
        """本机有没有在监听 7890（iKuuu / Clash 的 mixed 端口）。有就给子进程用上。

        为什么要它：Python 不读 Windows 的「系统代理」设置，只认环境变量。iKuuu 切到系统代理模式时
        隧道网卡消失、命令行和网关就都连不上外网了；把 7890 塞进 env 之后，两种模式下子进程都能出网。
        """
        import socket as _sk

        for port in (7890, 7891, 7897, 1080):
            try:
                with _sk.create_connection(("127.0.0.1", port), timeout=0.25):
                    return f"http://127.0.0.1:{port}"
            except OSError:
                continue
        return ""

    def _run_tool(self, tool: Path, args: list[str], timeout: float):
        """跑 tools 里的脚本。子进程的 stdout 是管道 → Windows 下默认按 GBK 编，所以强制 UTF-8。"""
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        proxy = self._local_proxy()
        if proxy:
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                env.setdefault(k, proxy)
            env.setdefault("NO_PROXY", "127.0.0.1,localhost")
            env.setdefault("no_proxy", "127.0.0.1,localhost")
        cmd = [sys.executable, "-X", "utf8", str(tool), "--src", str(self.src)] + list(args)
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=timeout)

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
        """op = apply（拉数据，自动备份 + 体检 + 失败回滚）/ derived（让先验、快照失效）。"""
        tool = self.data_tool()
        if not tool:
            return False, "找不到 tools/sync_upstream.py", {}
        op = _s(body.get("op")) or "apply"
        args = ["--derived"] if op == "derived" else ["--apply", "--yes"]
        try:
            r = self._run_tool(tool, args, 300)
        except subprocess.TimeoutExpired:
            return False, "跑超时了（300 秒）", self.data_check(fresh=True)
        lines = [l for l in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines() if l.strip()]
        tail = "；".join(lines[-3:])[:300] if lines else "（没输出）"
        ok = r.returncode == 0
        return ok, tail, self.data_check(fresh=True)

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
                app.last_poll = time.time()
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
                        if path == "/api/update_info":
                            return self._json(app.update_info)
                        if path == "/api/net":
                            return self._json(app.net_status(fresh=(q.get("fresh") or ["0"])[0] == "1"))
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
                app.last_poll = time.time()
                body = self._body()
                if path == "/api/bye":
                    app.bye = time.time()
                    return self._json({"ok": True, "msg": ""})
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
                    if path == "/api/net":
                        ok, msg, st = app.net_op(_s(body.get("op"), 20))
                        return self._json({"ok": ok, "msg": msg, "status": st, "readonly": True})
                    if path == "/api/restart":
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

    def window_closed(self) -> bool:
        return bool(self.bye) and time.time() - self.bye > 4.0 and self.last_poll < self.bye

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
        self.httpd.shutdown()
        self.httpd.server_close()

    def watch(self, tick: float = 1.0) -> str:
        last = time.time()
        try:
            while not self.quit.wait(tick):
                now = time.time()
                if now - last > 20:
                    self.last_poll = now
                last = now
                if self.window_closed():
                    return "closed"
                if now - self.last_poll > SILENT_S and not self.launcher.running():
                    return "silent"
        except KeyboardInterrupt:
            return "interrupt"
        return "quit"


def _say(text: str) -> None:
    """往控制台说一句。pythonw 下没有控制台（sys.stdout 是 None），静默跳过。"""
    try:
        if sys.stdout is None or sys.stdout.closed:
            return
        print(text, flush=True)
    except Exception:  # noqa: BLE001
        pass


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="黎明界自动工具 · 界面")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-window", action="store_true", help="只起接口，不开窗口（自测、验收用）")
    ap.add_argument("--window", nargs=2, type=int, default=list(WINDOW_SIZE))
    a = ap.parse_args(argv)
    app = App(Path(a.root), a.port or free_port())
    app.serve()
    url = f"http://127.0.0.1:{app.httpd.server_address[1]}/?t={app.token}"
    _say(f"  界面地址：{url}")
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
    hint = app.G.open_window(url, tuple(a.window))
    if hint:
        _say(f"  {hint}")
    why = app.watch()
    _say(f"  退出（{why}）")
    app.close()
    if why == "restart":
        app.G.relaunch(None, app.src)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
