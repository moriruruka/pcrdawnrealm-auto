"""本机资料只读对照。输出只给用户看，决策逻辑不依赖历史库或日服库。"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import fields
from datetime import date
from pathlib import Path
import re
import sqlite3

from .availability import UnitCoverage
from .gamedata import GameData
from .snapshots import verify


TABLES = {
    "difficulty_data": "难度",
    "difficulty_enemy_data": "难度与敌方属性",
    "difficulty_effect": "难度效果",
    "quest_data": "关卡",
    "wave_group_data": "敌方阵容",
    "enemy_parameter": "敌方参数",
    "enter_guild": "出发公会",
    "npc_unit_enhance_data": "NPC 练度模板",
    "relic": "遗物",
    "relic_effect": "遗物效果",
    "skill_action_replace": "技能替换",
}


def _open(path: Path):
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True, timeout=1.)
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA trusted_schema=OFF")
    return con


def _table(db, suffix):
    """列名在国服不同版本中可能换序。逐列排列后比较，重复记录也计数。"""
    if suffix not in TABLES:
        raise ValueError("未登记的对照表")
    cursor = db.execute("SELECT * FROM labyrinth_" + suffix + " LIMIT 50001")
    names = [column[0] for column in cursor.description]
    order = sorted(range(len(names)), key=names.__getitem__)
    rows = Counter(tuple(row[i] for i in order) for row in cursor)
    if sum(rows.values()) > 50000 or not rows:
        raise ValueError("表大小超出只读对照范围")
    return sorted(names), rows


def compare_tables(before: Path, after: Path):
    results = {}
    with closing(_open(before)) as a, closing(_open(after)) as b:
        for key, label in TABLES.items():
            try:
                ak, av = _table(a, key)
                bk, bv = _table(b, key)
                results[key] = dict(label=label, state="一致" if ak == bk and av == bv else "有变化",
                                    before=sum(av.values()), after=sum(bv.values()))
            except (sqlite3.Error, ValueError, TypeError):
                results[key] = dict(label=label, state="无法核对")
    return results


def _names(gd, ids):
    return [f"{u}  {gd.units[u].name}" if u in gd.units else str(u) for u in sorted(ids)]


def _changed(a, b):
    return sorted(k for k in a.keys() & b.keys() if a[k] != b[k])


def _previous(gd, folder):
    for p in sorted(folder.glob("cn_*.json"), reverse=True):
        hit = re.fullmatch(r"cn_([0-9]{12})", p.stem)
        if not hit or hit[1] >= gd.version:
            continue
        try:
            old = GameData.load(p)
            verify(old, hit[1])
            return old
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError):
            continue
    return None


def cn_change(gd, folder, database):
    previous = _previous(gd, folder)
    if previous is None:
        return {"notice": "尚无可对照的较早国服快照。"}
    a, b = previous, gd
    changed = _changed(a.units, b.units)
    gear = [i for i in changed if (a.units[i].ue1, a.units[i].ue2) != (b.units[i].ue1, b.units[i].ue2)]
    changes = {str(i): [f.name for f in fields(b.units[i]) if getattr(b.units[i], f.name) != getattr(a.units[i], f.name)]
               for i in changed}
    stats = dict(previous=a.version, current=b.version, npc_added=_names(b, b.npc.keys() - a.npc.keys()),
                 npc_removed=_names(a, a.npc.keys() - b.npc.keys()), npc_changed=_names(b, _changed(a.npc, b.npc)),
                 new_units=_names(b, b.units.keys() - a.units.keys()), removed_units=_names(a, a.units.keys() - b.units.keys()),
                 changed_fields=changes, gear=_names(b, gear),
                 changed_quests=len(_changed(a.quests, b.quests)) + len(a.quests.keys() ^ b.quests.keys()),
                 changed_bosses=sum(a.quests.get(i) != b.quests.get(i) for i in a.quests.keys() | b.quests.keys()
                                    if any(q and q.kind == "boss" for q in (a.quests.get(i), b.quests.get(i)))))
    try:
        stats["tables"] = compare_tables(database / f"prod{a.version}.db", database / f"prod{b.version}.db")
    except (OSError, sqlite3.Error):
        stats["tables"] = {}
    return stats


def _dated(value):
    text = str(value)[:10].replace("-", "/")
    if not re.fullmatch(r"20\d\d/\d\d/\d\d", text):
        return ""
    try:
        date.fromisoformat(text.replace("/", "-"))
    except ValueError:
        return ""
    return text


def _latest(db, query):
    # 可选的交叉检查。旧版库缺字段时仍可查黎明界。
    try:
        return max((_dated(v) for v, in db.execute(query)), default="")
    except sqlite3.Error:
        return ""


def jp_info(gd, database):
    """只读取缓存中有标准表名的资料。版本号只在日服内部排序。"""
    candidates = []
    for path in database.glob("jp*.db"):
        m = re.fullmatch(r"jp([0-9]{6,12})", path.stem)
        if m and path.is_file():
            candidates.append((int(m[1]), path))
    skipped = []
    for version, path in sorted(candidates, reverse=True):
        try:
            with closing(_open(path)) as db:
                difficulties = [int(row[0]) for row in db.execute(
                    "SELECT DISTINCT difficulty FROM labyrinth_difficulty_data ORDER BY difficulty LIMIT 100")]
                quests = {int(q) for q, in db.execute("SELECT quest_id FROM labyrinth_quest_data LIMIT 10001")}
                npcs = list(db.execute(
                    "SELECT n.unit_id, u.unit_name, n.start_time FROM labyrinth_npc_unit_data AS n "
                    "LEFT JOIN unit_data AS u ON n.unit_id=u.unit_id ORDER BY n.start_time,n.unit_id LIMIT 2001"))
                if not difficulties or not 1 <= len(npcs) <= 2000 or not 1 <= len(quests) <= 10000:
                    raise ValueError("日服表为空或不完整")
                delta = [dict(id=int(u), name=str(name or "未知")[:60], start=str(start)[:10])
                         for u, name, start in npcs if int(u) not in gd.npc]
                latest = max((_dated(t) for _, _, t in npcs), default="")
                last = [dict(id=int(u), name=str(name or "未知")[:60], start=latest)
                        for u, name, t in npcs if latest and _dated(t) == latest]
                units = _latest(db, "SELECT DISTINCT start_time FROM unit_data WHERE unit_id BETWEEN 100101 AND 189999 AND unit_id%100=1 LIMIT 5000")
                gacha = _latest(db, "SELECT DISTINCT start_time FROM gacha_data LIMIT 10000")
                return dict(version=str(version), levels=difficulties, quests=len(quests),
                            last_npcs=last, units_date=units, gacha_date=gacha,
                            additional_quest_ids=len(quests - gd.quests.keys()), npc=len(npcs),
                            additional_npcs=delta, unreadable=skipped)
        except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
            skipped.append(str(version))
    return dict(notice="没有找到可读取的日服黎明界缓存。国服任务不受影响。", unreadable=skipped)


def report(gd, account, folder: Path, database: Path, blocked=()):
    verify(gd, gd.version)
    from . import install
    c = UnitCoverage.read(gd, account, blocked)
    return dict(cn=gd.version, calculator=install.current().get("tag") or "未知",
                scanned=len(account.units), scan_time=str(account.updated),
                usable=len(c.usable), npc_only=_names(gd, c.usable - c.account),
                own_only=_names(gd, c.usable - c.npc),
                deferred=c.details(), change=cn_change(gd, folder, database), jp=jp_info(gd, database))


def sections(r):
    from .simulator import cn_time_text

    def block(title, items):
        return [f"{title}  {len(items)} 人"] + ["    " + t for t in items]

    account = [f"国服快照  {cn_time_text(r['cn'])}    ·    扫描时间  {r['scan_time'] or '未知'}",
               f"账号已扫描 {r['scanned']} 人，结合国服 NPC 表后 {r['usable']} 人有可用练度。", "",
               *block("本次暂缓", r["deferred"]), "",
               *block("仅 NPC 表有练度", r["npc_only"]), "",
               *block("仅账号有练度，借用卡仍需 NPC 数据", r["own_only"]), "",
               "有练度的角色未必会在迷宫中出现，具体以游戏为准。预热通过也不能保证所有对局都能模拟。"]
    d = r["change"]
    if "notice" in d:
        changes = [d["notice"]]
    else:
        changes = [f"国服快照  {cn_time_text(d['previous'])}  →  {cn_time_text(d['current'])}", "",
                   *block("新增 NPC", d["npc_added"]), *block("移除 NPC", d["npc_removed"]),
                   *block("NPC 练度变化", d["npc_changed"]), *block("专武标记变化", d["gear"]),
                   *block("角色表新增", d["new_units"]), *block("角色表移除", d["removed_units"]), "",
                   f"角色表有 {len(d['changed_fields'])} 人的字段变化，含实装时间调整。",
                   f"变动关卡 {d['changed_quests']} 个，其中首领关 {d['changed_bosses']} 个。", ""]
        for row in d["tables"].values():
            counts = f"    {row['before']} → {row['after']} 行" if "before" in row else ""
            changes.append(f"{row['label']}    {row['state']}{counts}")
        if not d["tables"]:
            changes.append("国服原始库不齐，以上仅对照当前和上一次可读的国服快照。")
        changes.extend(["", "对照只覆盖列出的表和快照字段。角色技能、装备等其他数据也可能影响胜负。"])
    jp = r["jp"]
    if "notice" in jp:
        preview = [jp["notice"]]
    else:
        preview = [f"计算器程序  {r.get('calculator') or '未知'}    ·    计算器日服缓存  {jp['version']}"]
        for p in jp.get("last_npcs", ()):
            preview.append(f"黎明界 NPC 最晚记录  {p['start']}    {p['id']}    {p['name']}")
        dates = [f"{name} {jp[key]}" for name, key in (("角色表", "units_date"), ("卡池表", "gacha_date")) if jp.get(key)]
        if dates:
            preview.append("表中最晚开始日期    " + "    ·    ".join(dates))
        preview.extend(["", "难度 " + "、".join(map(str, jp["levels"])),
                        f"关卡 {jp['quests']} 个，国服快照未收录的关卡编号有 {jp['additional_quest_ids']} 个。",
                        f"NPC 表 {jp['npc']} 人。以下 {len(jp['additional_npcs'])} 人仅见于日服 NPC 表。", ""])
        preview.extend(f"{p['start']}    {p['id']}    {p['name']}" for p in jp["additional_npcs"])
    if jp.get("unreadable"):
        preview.append("未能读取的日服版本  " + "、".join(jp["unreadable"]))
    preview.extend(["", "各表的开始日期不能用于推算国服上线日期。程序更新也不代表日服缓存同步更新。",
                    "这里是 PCRCalculator 自带的日服缓存。后续难度和首领请看「战斗数据 → 日服资料库」。",
                    "对照仅读取本机文件，不替换国服数据，也不会改变选队、难度或结算选项。"])
    return {"角色可用性": "\n".join(account), "国服变动": "\n".join(changes), "日服参考": "\n".join(preview)}
