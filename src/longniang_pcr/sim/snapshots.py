"""只有和本次模拟进程完全同版的资料才能参与决策。旧版保留供回退。"""
from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from .gamedata import GameData, read_db


def verify(gd: GameData, version: str) -> None:
    if not re.fullmatch(r"[0-9]{12}", version) or gd.version != version:
        raise ValueError(f"国服快照版本不符，期望 {version}，实际 {gd.version}")
    for title, rows, low in (("关卡", gd.quests, 250), ("角色", gd.units, 280), ("遗物", gd.relics, 90),
                             ("公会", gd.guilds, 8), ("印记", gd.marks, 4), ("NPC", gd.npc, 250)):
        if len(rows) < low:
            raise ValueError(f"国服库的{title}表不完整，仅有 {len(rows)} 条")
    if not gd.ex_complete() or not gd.ex_items or not gd.fes:
        raise ValueError("国服库缺少特别装备或庆典角色信息")
    if any(not q.enemies or any(e.hp <= 0 for e in q.enemies) for q in gd.quests.values()):
        raise ValueError("国服库中有缺失敌人或生命值异常的关卡")
    for area in (3, 5):
        for kind in ("normal", "extreme", "boss"):
            if not gd.quests_for(kind, area, 5):
                raise ValueError(f"国服库缺少第 {area} 层的 {kind} 关卡")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def load(folder: Path, persistent: Path, version: str, *, force: bool = False) -> GameData:
    if not re.fullmatch(r"[0-9]{12}", version):
        raise ValueError("模拟程序未明确报告国服版本，已暂停自动决策")
    dest = folder / f"cn_{version}.json"
    db = persistent / f"prod{version}.db"
    if not force and dest.exists() and (not db.exists() or db.stat().st_mtime_ns <= dest.stat().st_mtime_ns):
        try:
            got = GameData.load(dest)
            verify(got, version)
            return got
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            if not db.exists():
                raise
    if not db.is_file():
        raise FileNotFoundError(f"没有 {db.name}，无法生成同版国服快照")
    before = db.stat()
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("pragma quick_check(1)").fetchone() != ("ok",):
            raise ValueError(f"{db.name} 完整性检查失败")
    gd = read_db(db, version)
    verify(gd, version)
    body = gd.to_json()
    verify(GameData.from_json(body), version)
    after = db.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError("读取期间数据库发生变化，请等下载完成后重试")
    if dest.exists():
        atomic_write(folder / "_old" / f"{dest.stem}-{dest.stat().st_mtime_ns}.json", dest.read_bytes())
    atomic_write(dest, body.encode("utf-8"))
    return gd
