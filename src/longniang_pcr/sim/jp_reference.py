"""公开日服 SQLite 资料的单独下载、只读复查和归档。与计算器缓存目录完全分开。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import hashlib
import http.client
import json
import os
import re
import sqlite3
import time
import uuid

from .labyrinth_reference import Catalog, read_database, require

REPO = "SonderXiaoming/priconne-database"
HOSTS = ("pcr.cialloworld.com", "priconne-database.vercel.app")
ASSET_HOSTS = ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com")
INDEX_SIZE = 3 * 1024 * 1024
DB_LIMIT = 160 * 1024 * 1024
FORMAT = 1


@dataclass(frozen=True)
class Release:
    version: str
    date: str
    sha256: str

    def __post_init__(self):
        require(is_version(self.version), "日服版本号无效")
        require(
            isinstance(self.sha256, str) and re.fullmatch("[0-9a-f]{64}", self.sha256), "缺少日服文件校验值"
        )
        require(
            isinstance(self.date, str) and re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", self.date),
            "版本日期格式错误",
        )
        date.fromisoformat(self.date)

    @property
    def tag(self):
        return f"database-jp-{self.version}"

    @property
    def filename(self):
        return f"master_jp_unhash_{self.version}_{self.date}.db"

    @property
    def url(self):
        # 下载地址只从固定仓库和已校验的版本、日期构造，不跟随清单内的任意地址。
        return f"https://github.com/{REPO}/releases/download/{self.tag}/{self.filename}"

    @classmethod
    def from_index(cls, v):
        require(isinstance(v, dict) and v.get("region") == "jp", "清单区服不匹配")
        item = cls(v.get("version"), v.get("date"), v.get("sha256"))
        require(
            (v.get("filename"), v.get("tag"), v.get("url")) == (item.filename, item.tag, item.url),
            "日服发布文件或来源不匹配",
        )
        return item


def is_version(value):
    return isinstance(value, str) and bool(re.fullmatch("1[0-9]{7}", value))


def read_index(obj):
    require(
        isinstance(obj, dict) and obj.get("repository") == REPO and obj.get("compression") == "none",
        "未识别的日服版本清单",
    )
    require(isinstance(obj.get("latest"), dict) and isinstance(obj.get("history"), list), "版本清单不完整")
    latest = Release.from_index(obj["latest"].get("jp"))
    refs = {}
    for v in obj["history"]:
        r = Release.from_index(v)
        require(r.version not in refs, "版本清单有重复条目")
        refs[r.version] = r
    require(refs and refs[max(refs)] == latest, "日服最新版本与历史不一致")
    return [refs[i] for i in sorted(refs, reverse=True)]


def _checked_url(url, hosts):
    u = urlsplit(url)
    require(
        u.scheme == "https"
        and u.hostname in hosts
        and u.port in (None, 443)
        and u.username is None
        and u.password is None,
        "日服来源地址不在允许范围",
    )
    return url


class _Redirect(HTTPRedirectHandler):
    def __init__(self, hosts):
        super().__init__()
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _checked_url(newurl, self.hosts))


def _fetch(url, hosts, timeout):
    req = Request(
        _checked_url(url, hosts),
        headers={"User-Agent": "Dawnrealm-reference/1.0", "Accept-Encoding": "identity"},
    )
    resp = build_opener(_Redirect(hosts)).open(req, timeout=timeout)
    try:
        _checked_url(resp.url, hosts)
        require(resp.status == 200, "服务器没有返回完整文件")
    except Exception:
        resp.close()
        raise
    return resp


def releases():
    errors = []
    for site in HOSTS:
        try:
            with _fetch("https://" + site + "/api/databases?region=jp&source=github", HOSTS, 12) as response:
                raw = response.read(INDEX_SIZE + 1)
                require(len(raw) <= INDEX_SIZE, "版本清单大小异常")
                return read_index(json.loads(raw.decode("utf-8-sig")))
        except (OSError, HTTPError, URLError, http.client.HTTPException, ValueError, RecursionError) as exc:
            errors.append(f"{site} {str(exc)[:140]}")
    raise RuntimeError("获取日服版本失败。已保留本机资料。" + " / ".join(errors))


def _sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _dump(path, content):
    data = json.dumps(
        content, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode("utf8")
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return hashlib.sha256(data).hexdigest()


def _folder(home, version):
    require(is_version(version), "不支持的日服版本")
    path = home / version
    require(path.resolve().parent == home.resolve() and path.resolve().name == version, "资料目录异常")
    return path


def _info(folder):
    path = folder / "release.json"
    require(
        path.resolve().parent == folder.resolve() and path.stat().st_size < 8192, "版本记录路径或大小异常"
    )
    metadata = json.loads(path.read_text("utf8"))
    require(
        isinstance(metadata, dict) and metadata.get("format") == FORMAT and metadata.get("repo") == REPO,
        "版本记录格式不兼容",
    )
    r = Release(metadata.get("version"), metadata.get("date"), metadata.get("sha256"))
    require(r.version == folder.name and metadata.get("source") == r.url, "版本记录与目录不符")
    return r, metadata


def local_versions(home):
    """只枚举版本目录，忽略下载中目录。实际打开时重新核对原库及摘要。"""
    if not home.is_dir():
        return []
    return sorted((p.name for p in home.iterdir() if is_version(p.name) and p.is_dir()), reverse=True)


@dataclass
class Local:
    release: Release
    catalog: Catalog
    folder: Path
    warning: str = ""


def load(home, version):
    folder = _folder(home, version)
    r, meta = _info(folder)
    path = folder / "master.db"
    require(
        path.stat().st_size <= DB_LIMIT
        and path.resolve().parent == folder.resolve()
        and _sha(path) == r.sha256,
        "日服原库校验不符",
    )
    index = folder / "labyrinth.json"
    require(
        index.stat().st_size <= DB_LIMIT
        and index.resolve().parent == folder.resolve()
        and _sha(index) == meta.get("catalog_sha256"),
        "日服导出资料校验不符",
    )
    # 浏览和数值核对均以通过校验的原始 SQLite 为准。
    obj = read_database(path, verify=False)
    require(meta.get("stats") == obj.stats(), "日服统计不符，请重新同步")
    return Local(r, obj, folder)


def latest_local(home):
    skipped = []
    for v in local_versions(home):
        try:
            got = load(home, v)
            if skipped:
                got.warning = "已跳过损坏的日服资料 " + "、".join(skipped) + "。可重新同步。"
            return got
        except (OSError, ValueError, sqlite3.Error, RecursionError):
            skipped.append(v)
    if skipped:
        raise ValueError("本地日服资料无法校验，可重新同步。")
    return None


def _write_db(stream, filepath, expected, progress):
    size = 0
    start = time.monotonic()
    digest = hashlib.sha256()
    with filepath.open("xb") as f:
        while True:
            block = stream.read(512 * 1024)
            if not block:
                break
            if not size:
                require(block.startswith(b"SQLite format 3\0"), "下载的文件不是 SQLite 数据库")
            size += len(block)
            require(size <= DB_LIMIT and time.monotonic() - start < 240, "日服文件过大或传输超时")
            digest.update(block)
            f.write(block)
            if progress:
                progress(f"已读取 {size / 1024**2:.1f} MB")
        f.flush()
        os.fsync(f.fileno())
    require(size > 0 and digest.hexdigest() == expected, "日服文件 SHA-256 不一致，未启用")


def install(home: Path, item: Release, *, source: Path | None = None, progress=None):
    """同版校验通过就复用。网络和本地导入走相同流程，任何失败均不移除可用旧版。"""
    dst = _folder(home, item.version)
    home.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        try:
            local = load(home, item.version)
        except (OSError, sqlite3.Error, ValueError, RecursionError):
            local = None
        if local:
            require(local.release == item, "同版本清单与已验证的本机文件不同，停止替换")
            return local, False
    with TemporaryDirectory(dir=home, prefix=".incoming-") as temp:
        stage = Path(temp) / item.version
        stage.mkdir()
        path = stage / "master.db"
        if source is None:
            with _fetch(item.url, ASSET_HOSTS, 35) as r:
                _write_db(r, path, item.sha256, progress)
        else:
            with source.open("rb") as r:
                _write_db(r, path, item.sha256, progress)
        if progress:
            progress("核对难度、首领、波次与敌方参数…")
        obj = read_database(path)
        require(len(obj.levels) >= 10 and len(obj.bosses[10]) == 10, "未包含日服难度 6～10 的全部首领")
        require(any(re.search(r"[ぁ-ヿ]", obj.main(i)["name"]) for i in obj.bosses[5]), "首领名称与日服不符")
        body = dict(format=FORMAT, region="jp", source=item.url, release=asdict(item), **obj.body())
        sha = _dump(stage / "labyrinth.json", body)
        _dump(
            stage / "release.json",
            dict(
                format=FORMAT,
                repo=REPO,
                source=item.url,
                **asdict(item),
                stats=obj.stats(),
                catalog_sha256=sha,
            ),
        )
        result = load(Path(temp), item.version)
        backup = None
        if dst.exists():
            # 不覆盖正常同版本，也不清理未知目录。仅保留已损坏版本以排查。
            require(
                dst.is_dir() and not dst.is_symlink() and (dst / "release.json").is_file(),
                "同名目录不是本工具的资料目录",
            )
            try:
                existing = load(home, item.version)
            except (OSError, sqlite3.Error, ValueError, RecursionError):
                backup = home / (".broken-" + item.version + "-" + uuid.uuid4().hex)
                dst.rename(backup)
            else:
                require(existing.release == item, "同版本的发布标识已变，保留本机版本")
                return existing, False
        try:
            stage.rename(dst)
        except BaseException:
            if backup is not None and not dst.exists():
                backup.rename(dst)
            raise
        result.folder = dst
        return result, True


def update(home: Path, version="", *, progress=None):
    if version:
        require(is_version(version), "请指定 8 位日服版本")
    if progress:
        progress("正在查询日服版本…")
    items = releases()
    item = next((r for r in items if not version or r.version == version), None)
    require(item is not None, "公开清单内没有该版本")
    if not version:
        try:
            previous = latest_local(home)
        except ValueError:
            previous = None
        if previous:
            require(item.version >= previous.release.version, "公开清单早于本机，保留较新的日服版本")
            if item == previous.release:
                return previous, False
    return install(home, item, progress=progress)


def trial_results(local, path):
    """读取同一原库下的历史试算。资料缺失、版本不同或报告不完整均显示未复测。"""
    try:
        if path.stat().st_size > 4 * 1024 * 1024:
            return "", {}
        obj = json.loads(path.read_text("utf8"))
        if obj["version"] != local.release.version or obj["sha256"] != local.release.sha256:
            return "", {}
        engine = obj["engine"]
        seeds = set(obj["seeds"])
        if not seeds or not re.fullmatch(r"v\d+(?:\.\d+){2,3}", engine):
            return "", {}

        def outcomes(name):
            result = {}
            for row in obj[name]:
                qid, seed = row["id"], row["seed"]
                if (
                    seed not in seeds
                    or seed in result.get(qid, {})
                    or row["expected"] != local.catalog.main(qid)["hp"]
                ):
                    raise ValueError("试算记录无法匹配")
                result.setdefault(qid, {})[seed] = row["ok"] is True and row["frames"] > 0
            return {qid: all(r.values()) for qid, r in result.items() if r.keys() == seeds}

        raw = outcomes("raw")
        shared = outcomes("shared") if obj.get("identical") and obj["identical"] == obj["controls"] else {}
        labels = {
            i: ("原库可算" if success else "仅试验可算" if shared.get(i) else "有失败")
            for i, success in raw.items()
        }
        return f"PCRCalculator {engine} · {len(seeds)} 组种子", labels
    except (OSError, ValueError, IndexError, KeyError, TypeError, RecursionError):
        return "", {}
