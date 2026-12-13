r"""界面工程的机械验收（契约 v1）：文件齐不齐、有没有外链、锚点在不在、API 有没有越界、app.js 过不过 node --check。

用法：
    python tools\accept_app.py [--dir app\web] [--contract docs\APP_CONTRACT.md] [--json]

退出码 0 = 全过；1 = 有 FAIL。输出每行一条 CHECK，末尾 SUMMARY。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = ("index.html", "style.css", "app.js")
API_ALLOWED = {
    "/api/ping", "/api/menu", "/api/state", "/api/stats", "/api/update_info",
    "/api/run", "/api/stop", "/api/input", "/api/prefs", "/api/accounts",
    "/api/first_skip", "/api/sim", "/api/restart", "/api/quit", "/api/bye",
    "/api/data", "/api/stats/export", "/api/stats/import", "/api/stats/reset",
}
EXTERNAL = (
    re.compile(r"""https?://(?!127\.0\.0\.1|localhost)""", re.I),
    re.compile(r"""@import\s+(?:url\()?["']?(?:https?:)?//""", re.I),
    re.compile(r"""url\(\s*["']?(?:https?:)?//""", re.I),
)
MAX_JS_LINES = 2400  # 整个 SPA 塞进一个文件：1800~2000 行是正常体量


def anchors_from_contract(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return sorted(set(re.findall(r"#[A-Za-z][A-Za-z0-9_-]*", text)))


def api_used(js: str) -> set[str]:
    found = re.findall(r"""/api/[a-z_]+(?:/[a-z_]+)*""", js)
    return {f.rstrip("/") for f in found}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="app/web")
    ap.add_argument("--contract", default="docs/APP_CONTRACT.md")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    d = (ROOT / a.dir).resolve()
    rows: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, info: str = "") -> NoReturn:  # noqa: F821
        rows.append((name, bool(ok), info))

    texts: dict[str, str] = {}
    for f in REQUIRED:
        p = d / f
        exists = p.is_file() and p.stat().st_size > 200
        chk(f"file:{f}", exists, f"{p.stat().st_size}B" if p.is_file() else "missing")
        if exists:
            texts[f] = p.read_text(encoding="utf-8", errors="replace")

    html, css, js = texts.get("index.html", ""), texts.get("style.css", ""), texts.get("app.js", "")

    ext = []
    for name, body in (("index.html", html), ("style.css", css), ("app.js", js)):
        for pat in EXTERNAL:
            for m in pat.finditer(body):
                line = body[: m.start()].count("\n") + 1
                ext.append(f"{name}:{line}: {body[max(0, m.start() - 20): m.start() + 40]!r}")
    chk("no-external", not ext, "; ".join(ext[:3]))

    want = anchors_from_contract(ROOT / a.contract)
    missing = [w for w in want if f'id="{w[1:]}"' not in html]
    chk("dom-anchors", not missing, f"{len(want) - len(missing)}/{len(want)}" + (f" 缺 {missing}" if missing else ""))

    chk("html-lang-zh", 'lang="zh-CN"' in html or 'lang="zh-cn"' in html.lower(), "")
    chk("html-css-link", 'href="style.css"' in html, "")
    chk("html-js-link", 'src="app.js"' in html, "")

    used = api_used(js) if js else set()
    bad = sorted(used - API_ALLOWED)
    chk("api-whitelist", bool(js) and not bad, f"用到的 {len(used)} 个" + (f" 越界 {bad}" if bad else ""))
    chk("api-token", 'URLSearchParams' in js and re.search(r"""location\.search""", js) is not None, "")
    chk("api-poll-state", "/api/state" in used and "setTimeout" in js or "setInterval" in js, "")

    lines = js.count("\n") + 1 if js else 0
    chk("js-lines", 0 < lines <= MAX_JS_LINES, f"{lines} 行（上限 {MAX_JS_LINES}）")

    node = shutil.which("node")
    if not js:
        chk("node-check", False, "没有 app.js")
    elif not node:
        chk("node-check", False, "本机没有 node")
    else:
        p = subprocess.run([node, "--check", str(d / "app.js")], capture_output=True, text=True, timeout=60)
        chk("node-check", p.returncode == 0, (p.stderr or p.stdout).strip()[:300])

    if a.json:
        print(json.dumps([{"check": n, "ok": o, "info": i} for n, o, i in rows], ensure_ascii=False, indent=1))
    else:
        for n, o, i in rows:
            print(f"CHECK {'PASS' if o else 'FAIL'} {n}" + (f"  {i}" if i else ""))
    failed = [n for n, o, _ in rows if not o]
    print(f"SUMMARY {len(rows) - len(failed)}/{len(rows)} pass" + (f" failed={failed}" if failed else " all-pass"))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
