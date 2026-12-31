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
    python tools\sync_upstream.py --derived               # 数据换过之后：按本地国服库重建同版快照

安全：
    * 只连 api.github.com / 只认 REPO 这一个仓库；
    * 只写 WHITELIST 里的路径，写之前整份备份到 data/backup/upstream-<tag>/；
    * 写前与写后校验全部事实表，失败回滚，中断下次恢复。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import tempfile
from contextlib import contextmanager
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = "bwxnQAQ/xinlongniang-pcr"
API = "https://api.github.com"
UA = "xinlongniang-data-sync/1.0"
DEFAULT_SRC = Path(__file__).resolve().parents[1] / "src"

# 只同步这些（src 下的相对路径）——事实数据
if __package__:
    from .data_guard import FILES as WHITELIST, MAX_BYTES, validate
else:
    from data_guard import FILES as WHITELIST, MAX_BYTES, validate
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
                body = r.read(2 * MAX_BYTES + 1)
                if len(body) > 2 * MAX_BYTES:
                    raise NetError("响应过大")
                return body
        except urllib.error.HTTPError as e:
            if e.code in (403, 408, 429, 500, 502, 503, 504) and i + 1 < tries:
                time.sleep(3 * (i + 1))
                last = e
                continue
            raise NetError(f"HTTP {e.code}：{url}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            if i + 1 < tries:
                time.sleep(2 * (i + 1))
                continue
            raise NetError(f"连不上 GitHub（{getattr(e, 'reason', e)}），请检查网络") from None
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
    names = [n for n in names if re.fullmatch(r"[vV]?[0-9]+(?:[.][0-9]+)*", n)]
    if not names:
        raise NetError("仓库没有 tag")
    return max(names, key=parse_ver)


def tree(tag: str) -> dict[str, dict]:
    if not re.fullmatch(r"[vV]?[0-9]+(?:\.[0-9]+)*", tag):
        raise NetError("无效的上游版本号")
    data = _json(f"{API}/repos/{REPO}/git/trees/{tag}?recursive=1")
    if data.get("truncated") or not data.get("tree"):
        raise NetError("上游文件清单不完整")
    return {n["path"]: n for n in data["tree"] if n.get("type") == "blob" and
            not any(x in n["path"] for x in ("..", chr(92), ":"))}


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
        data_rows.append({"path": rel, "state": state, "sha": theirs, "local_sha": have,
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


def _relative(src: Path, rel: str) -> Path:
    if rel not in WHITELIST or not (src / rel).resolve().is_relative_to((src / "data").resolve()):
        raise ValueError("文件超出数据白名单")
    return src / rel


def _write(path: Path, body: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_bytes(body)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _recover(src: Path, journal: Path):
    if not journal.exists():
        return
    info = json.loads(journal.read_text("utf-8"))
    name = info["backup"]
    if not re.fullmatch(r"upstream-[vV]?[0-9.]+-[0-9-]+", name):
        raise ValueError("更新日志中的备份目录无效")
    backup = journal.parent / name
    for rel, digest in info["before"].items():
        target = _relative(src, rel)
        if digest is None:
            target.unlink(missing_ok=True)
        else:
            old = (backup / rel).read_bytes()
            if hashlib.sha256(old).hexdigest() != digest:
                raise ValueError(f"备份异常，请检查 {backup}")
            _write(target, old)
    journal.unlink()


@contextmanager
def transaction(src):
    folder = src / "data" / "backup"
    folder.mkdir(parents=True, exist_ok=True)
    journal = folder / "pending.json"
    with (folder / "sync.lock").open("a+b") as handle:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _recover(src, journal)
        yield journal


def recover(src):
    with transaction(src):
        pass


def _commit(src, journal, tag, previous, blobs):
    validate(src, blobs)
    backup = journal.parent / f"upstream-{tag}-{time.time_ns()}"
    backup.mkdir()
    before = {}
    for rel, raw in previous.items():
        before[rel] = None
        if raw is not None:
            _write(backup / rel, raw)
            before[rel] = hashlib.sha256(raw).hexdigest()
    record = json.dumps(dict(tag=tag, backup=backup.name, before=before,
                             after={r: hashlib.sha256(v).hexdigest() for r, v in blobs.items()}),
                        ensure_ascii=False, indent=2).encode("utf-8")
    _write(backup / "manifest.json", record)
    _write(journal, record)
    try:
        for rel, raw in blobs.items():
            _write(src / rel, raw)
            if (src / rel).read_bytes() != raw:
                raise OSError(f"{rel} 写入复核失败")
        validate(src)
        journal.unlink()
    except BaseException:
        _recover(src, journal)
        raise
    return backup


def backup_info(src):
    """返回最近的操作。允许再撤销一次回退，因此恢复的目标也会保存成新备份。"""
    folder = src / "data/backup"
    found = []
    for f in folder.glob("upstream-*/manifest.json"):
        if re.fullmatch(r"upstream-[vV]?[0-9.]+-[0-9]+", f.parent.name):
            found.append((int(f.parent.name.rsplit("-", 1)[1]), f))
    if not found:
        raise ValueError("暂无可恢复的公共数据备份")
    f = max(found)[1]
    d = json.loads(f.read_text("utf-8"))
    if (d["backup"] != f.parent.name or not f.resolve().is_relative_to(folder.resolve())
            or not re.fullmatch(r"[vV]?[0-9]+(?:\.[0-9]+)*", d["tag"])
            or not d["before"] or set(d["before"]) != set(d["after"])):
        raise ValueError("备份清单不完整")
    return d


def restore_last(src, expected):
    with transaction(src) as journal:
        record = backup_info(src)
        if record["backup"] != expected:
            raise ValueError("备份已变化，请重新确认")
        base = journal.parent / record["backup"]
        before, restore = {}, {}
        for rel, sha in record["before"].items():
            live = _relative(src, rel)
            if not sha:
                raise ValueError("备份中缺少原文件，已取消恢复")
            now = live.read_bytes()
            old = (base / rel).read_bytes()
            if hashlib.sha256(now).hexdigest() != record["after"][rel]:
                raise ValueError(f"{rel} 已再次修改，不能直接覆盖")
            if hashlib.sha256(old).hexdigest() != sha:
                raise ValueError(f"{rel} 的备份校验失败")
            before[rel] = now
            restore[rel] = old
        _commit(src, journal, record["tag"], before, restore)
    return len(restore)


def apply(src: Path, tag: str, rows: list[dict], assume_yes: bool) -> int:
    if not re.fullmatch(r"[vV]?[0-9]+(?:\.[0-9]+)*", tag):
        raise ValueError("发布版本号不合法")
    if any(r["state"] == "上游没有" for r in rows):
        raise ValueError("上游缺少预期的文件，未修改本地数据")
    todo = [r for r in rows if r["state"] in ("有更新", "本地缺")]
    if not todo:
        validate(src)
        say("识别表和评分表未发现差异。")
        return 0
    if not assume_yes and input(f"同步 {tag} 的 {len(todo)} 份数据？(y/N) ").strip().lower() not in ("y", "yes"):
        say("已取消。")
        return 0
    with transaction(src) as journal:
        blobs, previous = {}, {}
        for r in rows:
            if "local_sha" in r and r["local_sha"] != local_sha(_relative(src, r["path"])):
                raise ValueError("检查后本地数据已变化，请重新检查")
        for r in todo:
            rel = r["path"]
            target = _relative(src, rel)
            if rel in blobs or not re.fullmatch(r"[0-9a-f]{40}", r["sha"]) or not 0 < r["size"] <= MAX_BYTES:
                raise ValueError(f"{rel} 发布清单不合法")
            raw = _blob_text(r["sha"])
            if len(raw) != r["size"] or blob_sha(raw) != r["sha"]:
                raise ValueError(f"{rel} 下载内容与发布清单不符")
            blobs[rel] = raw
            previous[rel] = target.read_bytes() if target.exists() else None
        backup = _commit(src, journal, tag, previous, blobs)
    say(f"{tag} 已校验并更新 {len(blobs)} 份数据，旧版在 {backup.name}")
    return 0


def derived(src: Path, version="") -> int:
    """按本地的国服数据库重建同版本快照，不清空旧版本。"""
    sys.path.insert(0, str(src.resolve()))
    from longniang_pcr import config
    from longniang_pcr.sim import snapshots
    from longniang_pcr.sim.simulator import default_cache_dir
    import os
    os.environ.setdefault("LNPCR_RUNTIME", str(src.resolve().parent / "state"))
    cache = Path(config.load()["sim"].get("persistent_data_path") or default_cache_dir())
    versions = sorted(p.stem[4:] for p in cache.glob("prod*.db") if re.fullmatch("prod[0-9]{12}", p.stem))
    if not version and versions:
        version = versions[-1]
    if not version or version not in versions:
        raise ValueError("没有对应的国服数据库，请先启动模拟程序")
    with transaction(src):
        gd = snapshots.load(src / "data/gamedata", cache, version, force=True)
    say(f"已用本地国服库 {gd.version} 重建 {len(gd.quests)} 个关卡、{len(gd.units)} 个角色，旧快照已保留。")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="跟进上游的事实数据（不改代码）")
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC, help="项目 src 目录")
    ap.add_argument("--check", action="store_true", help="只看，不改")
    ap.add_argument("--apply", action="store_true", help="把有更新的数据拉下来")
    ap.add_argument("--derived", action="store_true", help="从本地国服数据库重建同版快照，保留旧版")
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
        if a.apply:
            recover(src)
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
    if not a.check and not a.json:
        say("\n（--check 只是看一眼；要换数据加 --apply）")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        say(f"数据操作失败，{exc}")
        sys.exit(1)
