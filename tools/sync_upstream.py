#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""跟进上游的数据（不改代码）：把 bwxnQAQ/xinlongniang-pcr 的事实数据同步过来，并报告代码漂移。

为什么只同步数据：
    这个 fork 的判断模块（judge/{gp,onet,search,pools,prior}.py）、截图后端（ops/device/bluestacks.py）
    都与上游不同，整包替换会把改动冲掉。真正会过期的是「事实数据」——敌人名字/别名、事件数值、头像库、
    先验训练数据。代码层的变化只报告，不自动改。

用法：
    python tools\sync_upstream.py --check                 # 只看：上游最新 tag、每个数据文件是新的还是旧的、代码漂移多少
    python tools\sync_upstream.py --check --json
    python tools\sync_upstream.py --apply                 # 把有更新的数据文件拉下来（自动备份、默认确认一次）
    python tools\sync_upstream.py --apply --tag v1.11 --yes
    python tools\sync_upstream.py --derived               # 数据换过之后：让先验/快照失效，下次开跑自动重算

安全：
    * 只连 api.github.com / 只认 REPO 这一个仓库；
    * 只写 WHITELIST 里的路径，写之前整份备份到 data/backup/upstream-<tag>/；
    * 写完自动跑 tools\validate_data.py，有 FAIL 就回滚。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import os
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = "bwxnQAQ/xinlongniang-pcr"
API = "https://api.github.com"
UA = "xinlongniang-data-sync/1.0"
DEFAULT_SRC = Path(os.environ.get("PCR_ROOT") or Path(__file__).resolve().parent.parent)

# 只同步这些（src 下的相对路径）——事实数据
WHITELIST = (
    "data/enemies.json",
    "data/events.json",
    "data/faces.json",
    "data/train/v3/先验.json",
    "data/train/v3/单人分_满练/训练数据.json",
    "data/train/v3/单人分_低练度/训练数据.json",
)
WHITELIST_DIRS = ("data/train/v3",)          # 这些目录里上游新增的文件也算数据（只提示，不自动拉）

# 代码漂移只报告这些目录（不写）
CODE_DIRS = ("longniang_pcr/", "tools/")


def say(text: str = "") -> None:
    print(text, flush=True)


class NetError(RuntimeError):
    pass


def _get(url: str, accept: str = "application/vnd.github+json", tries: int = 3) -> bytes:
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and i + 1 < tries:
                time.sleep(3 * (i + 1))
                last = e
                continue
            raise NetError(f"HTTP {e.code}：{url}") from None
        except urllib.error.URLError as e:
            last = e
            if i + 1 < tries:
                time.sleep(2 * (i + 1))
                continue
            raise NetError(f"连不上 GitHub（{e.reason}）：检查网络 / 虚拟网卡") from None
    raise NetError(f"拿不到：{url}（{last}）") from None


def _json(url: str):
    return json.loads(_get(url).decode("utf-8"))


def blob_sha(data: bytes) -> str:
    """和 git 一样的 blob 哈希：sha1("blob <len>\0" + content)。"""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def local_sha(path: Path) -> str:
    """本地文件的 git blob 哈希。Windows 上检出的是 CRLF，GitHub 上是 LF：
    先按 LF 归一化再算，不然每个文件都显示「不同」（实测 106/109 全是换行差异）。"""
    try:
        return blob_sha(path.read_bytes().replace(b"\r\n", b"\n"))
    except OSError:
        return ""


def parse_ver(tag: str) -> tuple:
    out = []
    for part in tag.lstrip("vV").replace("-", ".").split("."):
        out.append(int(part) if part.isdigit() else 0)
    return tuple(out)


def latest_tag() -> str:
    tags = _json(f"{API}/repos/{REPO}/tags")
    names = [t["name"] for t in tags if isinstance(t, dict) and t.get("name")]
    if not names:
        raise NetError("仓库没有 tag")
    return max(names, key=parse_ver)


def tree(tag: str) -> dict[str, dict]:
    data = _json(f"{API}/repos/{REPO}/git/trees/{tag}?recursive=1")
    return {n["path"]: n for n in data.get("tree", []) if n.get("type") == "blob"}


def compare(src: Path, tag: str) -> dict:
    """对一遍：白名单数据文件、以及代码目录的漂移情况。"""
    up = tree(tag)
    data_rows = []
    for rel in WHITELIST:
        node = up.get(rel)
        mine = src / rel
        have = local_sha(mine)
        theirs = (node or {}).get("sha", "")
        if not node:
            state = "上游没有"
        elif not mine.is_file():
            state = "本地缺"
        elif theirs == have:
            state = "一致"
        else:
            state = "有更新"
        data_rows.append({"path": rel, "state": state, "sha": theirs,
                          "size": (node or {}).get("size", 0),
                          "local_size": mine.stat().st_size if mine.is_file() else 0})

    extra = []
    for rel in WHITELIST_DIRS:
        for path in up:
            if path.startswith(rel + "/") and path not in WHITELIST and path.endswith(".json"):
                extra.append(path)

    code_rows = []
    for path, node in up.items():
        if not path.startswith(CODE_DIRS):
            continue
        mine = src / path
        if not mine.is_file():
            code_rows.append({"path": path, "state": "本地缺"})
        elif local_sha(mine) != node.get("sha", ""):
            code_rows.append({"path": path, "state": "不同"})

    return {"tag": tag, "data": data_rows, "extra": sorted(extra), "code": code_rows,
            "code_total": sum(1 for p in up if p.startswith(CODE_DIRS))}


def _blob_text(sha: str) -> bytes:
    data = _json(f"{API}/repos/{REPO}/git/blobs/{sha}")
    if data.get("encoding") == "base64":
        return base64.b64decode(data["content"])
    return str(data.get("content", "")).encode("utf-8")


def apply(src: Path, tag: str, rows: list[dict], assume_yes: bool) -> int:
    todo = [r for r in rows if r["state"] in ("有更新", "本地缺")]
    if not todo:
        say("数据已经是最新的了，什么都没改。")
        return 0
    say(f"要换的 {len(todo)} 个文件（上游 {tag}）：")
    for r in todo:
        say(f"  · {r['path']}  {r['local_size'] // 1024} KB → {r['size'] // 1024} KB")
    if not assume_yes:
        try:
            ans = input("继续？(y/N) ").strip().lower()
        except EOFError:
            say("（没有交互终端：加 --yes 才会真换）")
            return 0
        if ans not in ("y", "yes"):
            say("取消了。")
            return 0

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = src / "data" / "backup" / f"upstream-{tag}-{stamp}"
    backup.mkdir(parents=True, exist_ok=True)

    for r in todo:
        rel, dst = r["path"], src / r["path"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_file():
            keep = backup / rel
            keep.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, keep)
        data = _blob_text(r["sha"])
        dst.write_bytes(data)
        got = blob_sha(dst.read_bytes())
        if got != r["sha"]:
            say(f"！{rel} 写完对不上（{got[:8]} != {r['sha'][:8]}），停在这里，备份在 {backup}")
            return 2
        say(f"✓ {rel}（{len(data) // 1024} KB）")

    (backup / "manifest.json").write_text(json.dumps(
        {"tag": tag, "at": stamp, "files": [r["path"] for r in todo]}, ensure_ascii=False, indent=2), encoding="utf-8")
    say(f"备份在 {backup}")

    say("\n体检一下（tools/validate_data.py）：")
    code = subprocess.call([sys.executable, str(Path(__file__).with_name("validate_data.py")), "--src", str(src)])
    if code != 0:
        say("\n体检没过 → 回滚。")
        for r in todo:
            keep = backup / r["path"]
            if keep.is_file():
                shutil.copy2(keep, src / r["path"])
            elif (src / r["path"]).is_file():
                (src / r["path"]).unlink()          # 本来没有这个文件：回滚就是把它删掉
        say("已回滚到换之前的版本。")
        return 1
    say("\n好了。先验/快照要不要重算：python tools\\sync_upstream.py --derived")
    return 0


def derived(src: Path) -> int:
    """数据换过之后让派生数据失效：先验标记过期，旧快照挪走（下次开跑按 PCRCalculator 的库重建）。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    note = src / "data" / "train" / "v3" / ".stale"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(f"上游数据在 {stamp} 更新过：先验可能已经对不上国服数据，跑一局或重算先验。\n", encoding="utf-8")
    say(f"✓ 标了先验过期：{note}")

    snaps = sorted((src / "data" / "gamedata").glob("cn_*.json"))
    if not snaps:
        say("· 没有游戏资料快照，不用挪（下次开跑会从库里重建）")
    else:
        old = src / "data" / "gamedata" / "_old" / time.strftime("%Y%m%d-%H%M%S")
        old.mkdir(parents=True, exist_ok=True)
        for snap in snaps:
            shutil.move(str(snap), str(old / snap.name))
            say(f"✓ 挪走旧快照 {snap.name} → {old}")
        say("· 下次开跑会用 PCRCalculator 的国服库重建快照（角色/关卡/遗物跟着新的走）")

    say("\n接下来：python tools\\validate_data.py 复查一遍；先验要重算时按 README 的流程跑。")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="跟进上游的事实数据（不改代码）")
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC, help="项目 src 目录")
    ap.add_argument("--check", action="store_true", help="只看，不改")
    ap.add_argument("--apply", action="store_true", help="把有更新的数据拉下来")
    ap.add_argument("--derived", action="store_true", help="数据换过后让先验/快照失效")
    ap.add_argument("--tag", default="", help="指定上游 tag（默认最新）")
    ap.add_argument("--yes", action="store_true", help="不问，直接换")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args(argv)

    src = a.src
    if not (src / "longniang_pcr").is_dir():
        say(f"× {src} 里没有 longniang_pcr（--src 要指到 src 目录）")
        return 2

    if a.derived:
        return derived(src)

    try:
        tag = a.tag or latest_tag()
        rep = compare(src, tag)
    except NetError as e:
        say(f"× {e}")
        return 3

    if a.json:
        say(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        say(f"上游最新：{tag}（{REPO}）")
        say(f"本机：{src}")
        say("")
        say("事实数据：")
        for r in rep["data"]:
            mark = {"一致": "=", "有更新": "↑", "本地缺": "+", "上游没有": "?"}[r["state"]]
            say(f"  {mark} {r['path']:<44} {r['state']:<6} {r['local_size'] // 1024:>5} KB → {r['size'] // 1024:>5} KB")
        if rep["extra"]:
            say("  · 上游还有这些数据文件（不在白名单里，看一眼要不要一起跟进）：")
            for p in rep["extra"][:12]:
                say(f"      {p}")
        say("")
        drift = rep["code"]
        say(f"代码漂移（只提示，不自动改）：上游 {rep['code_total']} 个文件里，{len(drift)} 个与本机不同")
        for r in drift[:12]:
            say(f"  · {r['path']}  {r['state']}")
        if len(drift) > 12:
            say(f"  … 还有 {len(drift) - 12} 个")

    if a.apply:
        return apply(src, tag, rep["data"], a.yes)
    if not any(x in (a.check,) for x in (a.check,)) and not a.json:
        say("\n（--check 只是看一眼；要换数据加 --apply）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
