"""独立资料库的黎明界读取与校对。这里的关卡和练度不会进入选队流程。"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import time

from . import labyrinth_skills

# 通用 GameData.quests_for 没有 HELL，且快照只保留主属性的子集。
# 这里保留敌方完整数值和每个 quest_id，允许多个关卡引用同一波次。
KINDS = {1: "普通", 2: "极难", 3: "首领", 4: "HELL"}
CORE_STATS = ("unit_id", "level", "hp", "atk", "def", "magic_str", "magic_def", "union_burst_level")
SLOTS = tuple(f"enemy_id_{n}" for n in range(1, 6))
COLUMNS = {
    "difficulty_data": ("difficulty", "score_rate", "map_group_id", "skip_reward_treasure_box"),
    "difficulty_effect": ("id", "difficulty", "effect_name", "description"),
    "difficulty_enemy_data": ("difficulty", "enemy_id_1", "exec_timing_1"),
    "enemy_parameter": ("enemy_id", "name", *CORE_STATS),
    "wave_group_data": ("wave_group_id", *SLOTS),
    "quest_data": ("quest_id", "quest_type", "wave_group_id", "limit_time", "reward_id"),
    "npc_unit_data": ("unit_id", "start_time", "enhance_id"),
}
CAPS = dict(zip(COLUMNS, (100, 1500, 100, 30000, 10000, 20000, 3000)))


def require(ok, why):
    if not ok:
        raise ValueError(why)


def _index(db, suffix):
    table = "labyrinth_" + suffix
    # 表名只能来自上方的内部常量，拒绝同名视图和虚表。
    required = COLUMNS[suffix]
    if not db.execute(
        "SELECT 1 FROM pragma_table_list WHERE schema='main' AND type='table' AND name=?", (table,)
    ).fetchone():
        raise ValueError(f"资料缺少普通数据表 {table}")
    cur = db.execute(f"SELECT * FROM {table} LIMIT ?", (CAPS[suffix] + 1,))
    keys = {v[0] for v in cur.description}
    require(not set(required) - keys, f"{table} 缺少必要字段")
    out = {}
    for row in cur:
        # 老公开库仍有未标识的列，只保留确有名称的字段。缺列不推测、不补零。
        obj = {k: row[k] for k in row.keys() if re.fullmatch("[a-z][a-z_0-9]{0,39}", k)}
        pk = obj[required[0]]
        require(type(pk) is int and pk > 0 and pk not in out, f"{table} 主键重复或无效")
        require(
            all(
                type(x) in (int, float, str, type(None)) and (not isinstance(x, str) or len(x) <= 2048)
                for x in obj.values()
            ),
            f"{table} 字段类型或长度异常",
        )
        numeric = set(required) - {"name", "start_time", "effect_name", "description"}
        require(all(type(obj[k]) is int for k in numeric), f"{table} 必须使用整数编号或参数")
        if suffix == "npc_unit_data":
            require(isinstance(obj["start_time"], str), "NPC 日期类型错误")
        out[pk] = obj
    require(0 < len(out) <= CAPS[suffix], f"{table} 记录数异常")
    return out


def _date(text):
    try:
        return datetime.strptime(str(text).split(" ")[0].replace("-", "/"), "%Y/%m/%d").date().isoformat()
    except ValueError:
        return ""


@dataclass
class Catalog:
    levels: dict
    effects: dict
    modifiers: dict
    enemies: dict
    waves: dict
    quests: dict
    last_npcs: list
    npc_count: int
    bosses: dict
    partial: bool
    combat: dict = field(default_factory=dict)

    def body(self):
        return asdict(self)

    def stats(self):
        counts = Counter(q["quest_type"] for q in self.quests.values())
        return dict(
            levels=len(self.levels),
            quests=len(self.quests),
            waves=len(self.waves),
            enemies=len(self.enemies),
            normal=counts[1],
            extreme=counts[2],
            bosses=counts[3],
            hell=counts[4],
            boss_waves=len({q["wave_group_id"] for q in self.quests.values() if q["quest_type"] == 3}),
            hell_waves=len({q["wave_group_id"] for q in self.quests.values() if q["quest_type"] == 4}),
            npc=self.npc_count,
            last_npcs=self.last_npcs,
            partial=self.partial,
        )

    def party(self, qid):
        wave = self.waves[self.quests[qid]["wave_group_id"]]
        return [self.enemies[wave[k]] for k in SLOTS if wave[k]]

    def main(self, qid):
        wid = self.quests[qid]["wave_group_id"]
        # 一排小怪中，主敌人可能位于中间，且关卡号可与波次号不同。
        require(wid in (self.waves[wid][k] for k in SLOTS), f"关卡 {qid} 主敌人不在波次中")
        return self.enemies[wid]

    def hell(self, d):
        # 第 5 档的 HELL 数据复用了 3xx 奖励，不应将它展示为难度 3 的 HELL。
        if not any(
            x["difficulty"] == d and "HELL" in x["effect_name"].upper() for x in self.effects.values()
        ):
            return []
        return sorted(
            i
            for i, q in self.quests.items()
            if q["quest_type"] == 4
            and (q["reward_id"] // 100 == d if d > 5 else 1 <= q["reward_id"] // 100 <= 5)
        )


def _boss_groups(levels, quests, enemies, waves):
    """按首领波次归档。第五层高难度的 reward_id 仍是 553，不能按其百位分组。"""
    floors = {3: defaultdict(list), 5: defaultdict(list)}
    for i, q in quests.items():
        if q["quest_type"] == 3:
            floor, w = i // 100000 % 10, q["wave_group_id"]
            require(
                floor in floors and w in enemies and w in (waves[w][k] for k in SLOTS), f"首领主敌人异常 {i}"
            )
            floors[floor][w].append(i)
    grouped = {d: [] for d in sorted(levels)}
    for floor, by_wave in floors.items():
        order = sorted(by_wave)
        require(len(order) == 5 * (len(levels) - 1), f"第 {floor} 层的首领波次数已变化，请更新分组规则")
        previous = 0
        for d in range(2, len(levels) + 1):
            block = order[5 * (d - 2) : 5 * (d - 1)]
            ids = [min(by_wave[w]) for w in block]
            # 用两层的主敌人等级、每组规模和实际关卡限时交叉检查。
            low = min(enemies[w]["level"] for w in block)
            high = max(enemies[w]["level"] for w in block)
            require(low == high and previous < low, f"难度 {d} 第 {floor} 层首领等级分组异常")
            require(len({enemies[w]["unit_id"] for w in block}) == 5, "同档首领模型数量发生变化")
            require(len({quests[i]["limit_time"] for i in ids}) == 1, "同档首领战限时不一致")
            if floor == 3 and d >= 6:
                require(
                    all(quests[i]["reward_id"] // 100 == d for i in ids), "第三层高难度首领与奖励档位不一致"
                )
            previous = high
            if floor == 3 and d == 2:
                # 最低两档在第三层共享波次，但各有自己的关卡号与奖励。
                for w in block:
                    row = {quests[i]["reward_id"] // 100: i for i in by_wave[w]}
                    require(len(by_wave[w]) == 2 and set(row) == {1, 2}, "低难度首领关卡映射发生变化")
                    grouped[1].append(row[1])
                    grouped[2].append(row[2])
            else:
                require(all(len(by_wave[w]) == 1 for w in block), "首领波次出现额外别名")
                grouped[d].extend(ids)
    return grouped


def _load(db):
    a = {k: _index(db, k) for k in COLUMNS}
    levels, effects, modifiers, enemies, waves, quests, npcs = (a[k] for k in COLUMNS)
    require(5 <= len(levels) <= 30 and set(levels) == set(range(1, len(levels) + 1)), "难度表不连续")
    require(set(modifiers) == set(levels) == {x["difficulty"] for x in effects.values()}, "难度效果不完整")
    require(len(npcs) >= 250 and len(quests) >= 250, "关卡或 NPC 记录不完整")
    for n, r in levels.items():
        require(
            type(r["score_rate"]) is int and 0 < r["score_rate"] <= 10000 and r["map_group_id"] > 0,
            f"难度 {n} 倍率或地图异常",
        )
        require(
            modifiers[n]["enemy_id_1"] in enemies
            and all(not modifiers[n].get(k) or modifiers[n][k] in enemies for k in SLOTS),
            f"难度 {n} 效果参数缺失",
        )
    for r in effects.values():
        require(
            all(isinstance(r[x], str) and r[x].strip() for x in ("effect_name", "description")),
            "难度效果说明缺失",
        )
    for e in enemies.values():
        require(
            isinstance(e["name"], str)
            and 0 < len(e["name"]) <= 100
            and all(type(e[k]) is int for k in CORE_STATS)
            and min(e["hp"], e["level"], e["unit_id"]) > 0,
            f"敌人参数异常 {e['enemy_id']}",
        )
    for w, r in waves.items():
        ids = [r[k] for k in SLOTS]
        require(
            any(ids) and all(type(e) is int and (not e or e in enemies) for e in ids), f"波次 {w} 的敌人缺失"
        )
    for i, q in quests.items():
        area = i // 100000 % 10
        require(
            q["quest_type"] in KINDS
            and q["wave_group_id"] in waves
            and 1 <= area <= 5
            and area == q["reward_id"] // 10 % 10
            and 1 <= q["limit_time"] <= 600,
            f"关卡类型、层数或波次异常 {i}",
        )
        if q["quest_type"] == 4:
            w = q["wave_group_id"]
            require(w in (waves[w][k] for k in SLOTS) and area in (4, 5), f"HELL 敌方配置或层数变化 {i}")
    groups = _boss_groups(levels, quests, enemies, waves)
    starts = {i: _date(n["start_time"]) for i, n in npcs.items()}
    last = max(starts.values())
    require(bool(last), "无法确认 NPC 表日期")
    if not db.execute(
        "SELECT 1 FROM pragma_table_list WHERE schema='main' AND type='table' AND name='unit_data'"
    ).fetchone():
        raise ValueError("缺少角色表")
    units = dict(
        db.execute(
            "SELECT unit_id,unit_name FROM unit_data WHERE unit_id BETWEEN 100101 AND 199999 LIMIT 5000"
        )
    )
    featured = [
        dict(id=i, name=str(units.get(i) or "未知")[:60], start=last)
        for i in sorted(npcs)
        if starts[i] == last
    ]
    partial = (
        not all(f"main_skill_lv_{i}" in next(iter(enemies.values())) for i in range(1, 11))
        or not set(SLOTS) <= next(iter(modifiers.values())).keys()
    )
    cat = Catalog(levels, effects, modifiers, enemies, waves, quests, featured, len(npcs), groups, partial)
    if any(q["quest_type"] == 4 for q in quests.values()) or any(
        "HELL" in x["effect_name"].upper() for x in effects.values()
    ):
        for d in levels:
            if any(x["difficulty"] == d and "HELL" in x["effect_name"].upper() for x in effects.values()):
                require({i // 100000 % 10 for i in cat.hell(d)} == {4, 5}, f"难度 {d} 的 HELL 楼层不完整")
        expected = {i for i, q in quests.items() if q["quest_type"] == 4}
        mapped = [i for d in levels for i in cat.hell(d)]
        require(expected == set(mapped) and len(expected) == len(mapped), "HELL 关卡与难度效果无法一一对应")
    cat.combat = labyrinth_skills.read(db, cat, SLOTS)
    return cat


def read_database(path: Path, *, verify=True):
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * 1024 * 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 1024)
        end = time.monotonic() + 30
        db.set_progress_handler(lambda: int(time.monotonic() > end), 10000)
        if verify:
            require(db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok", "SQLite 完整性检查失败")
        try:
            return _load(db)
        except (KeyError, TypeError, IndexError, OverflowError) as e:
            raise ValueError("未能识别这版黎明界资料，保留已有版本") from e


def _changed(left, right, ignore=()):
    return sorted(k for k in left.keys() & right.keys() if k not in ignore and left[k] != right[k])


def compare(base: Catalog, reference: Catalog):
    """比较可对齐的已命名参数。中文和日文名称、描述不作数值差异。"""

    def diff(a, b, ignore=()):
        shared = a.keys() & b.keys()
        changed = {i: fields for i in sorted(shared) if (fields := _changed(a[i], b[i], ignore))}
        return dict(
            shared=len(shared),
            only_base=sorted(a.keys() - b.keys()),
            only_reference=sorted(b.keys() - a.keys()),
            changed=changed,
            different_fields=any(a[i].keys() != b[i].keys() for i in shared),
        )

    q = diff(base.quests, reference.quests)
    w = diff(base.waves, reference.waves)
    e = diff(base.enemies, reference.enemies, {"name"})
    boss0 = {i for i, r in base.quests.items() if r["quest_type"] == 3}
    boss = {i for i, r in reference.quests.items() if r["quest_type"] == 3}
    changed = []
    for i in sorted(boss0 & boss):
        wave = base.quests[i]["wave_group_id"]
        if (
            i in q["changed"]
            or wave in w["changed"]
            or any(x["enemy_id"] in e["changed"] for x in base.party(i))
        ):
            changed.append(i)
    return dict(
        combat=labyrinth_skills.compare(base.combat, reference.combat),
        quests=q,
        waves=w,
        enemies=e,
        levels=diff(base.levels, reference.levels),
        effects=diff(base.effects, reference.effects, {"effect_name", "description", "icon_name"}),
        modifiers=diff(base.modifiers, reference.modifiers),
        bosses=dict(
            shared=len(boss0 & boss),
            only_base=sorted(boss0 - boss),
            only_reference=sorted(boss - boss0),
            changed=changed,
        ),
        additional_levels=sorted(reference.levels.keys() - base.levels.keys()),
        same_stage=base.levels.keys() == reference.levels.keys()
        and {i for i, q in base.quests.items() if q["quest_type"] == 4}
        == {i for i, q in reference.quests.items() if q["quest_type"] == 4},
    )


def names_for(cn: Catalog | None):
    """只用国服波次中的主敌人建立别名，排除同模型的部位 A、B、C。"""
    names = defaultdict(set)
    if cn:
        for w in cn.waves:
            if w in cn.enemies:
                e = cn.enemies[w]
                names[e["unit_id"]].add(e["name"])
    return {k: next(iter(v)) for k, v in names.items() if len(v) == 1}


# 国服 unit_enemy_data 的同名系列，部分对应模型尚未在国服黎明界登场，中文只作展示。
DISPLAY_NAMES = {
    "ゼーン": "泽恩",
    "ミロク": "米洛克",
    "ミソラ": "美空",
    "ホーネットクイーン": "黄蜂女王",
    "グレーターゴーレム": "巨型魔像",
    "ダークガーゴイル": "暗黑滴水嘴兽",
    "フロストハウンド": "冰霜魔狼",
    "マダムエレクトラ": "厄勒克特拉夫人",
    "ベノムサラマンドラ": "毒液沙罗曼蛇",
    "キマイラ": "奇美拉",
    "ジャバウォック": "炸脖龙",
    "ラースドラゴン": "愤怒巨龙",
    "ゴブリンロード": "领主哥布林",
    "アルティマガーディアン": "究极守护者",
}


def display_name(enemy, names):
    return names.get(enemy["unit_id"]) or DISPLAY_NAMES.get(enemy["name"], enemy["name"])


def local_cn(folder: Path, version: str = ""):
    """有运行中的版本号就只读该版本，不把另一版缓存当作已加载的国服库。"""
    if version and not re.fullmatch(r"[0-9]{12}", version):
        return "", None, "无法确认计算器的国服版本。"
    choices = (
        [folder / f"prod{version}.db"]
        if version
        else sorted(
            (p for p in folder.glob("prod*.db") if re.fullmatch(r"prod[0-9]{12}", p.stem)), reverse=True
        )[:1]
    )
    if not choices or not choices[0].is_file():
        return version, None, "找不到对应的国服原始库，仍可查看日服资料。"
    db = choices[0]
    try:
        before = db.stat()
        if any(Path(str(db) + end).exists() for end in ("-wal", "-journal")):
            raise ValueError("国服库正在写入")
        data = read_database(db, verify=False)
        after = db.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("国服库正在更新")
        return db.stem[4:], data, "" if version else "使用最近的本地国服缓存。"
    except (OSError, sqlite3.Error, ValueError) as exc:
        return db.stem[4:], None, f"国服库暂不能核对。{exc}"
