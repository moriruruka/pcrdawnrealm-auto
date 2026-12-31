"""从公开主库关联黎明界的首领、HELL 全员及难度效果的直接技能。"""

from __future__ import annotations

import math
import re
import sqlite3

# table -> 关联键、主键、必需字段。不使用外部数据中的表名构造 SQL。
TABLES = {
    "unit_enemy_data": ("unit_id", "unit_id", "prefab_id"),
    "unit_attack_pattern": ("unit_id", "pattern_id", "loop_start", "loop_end", "atk_pattern_1"),
    "unit_skill_data": ("unit_id", "unit_id", "union_burst", "main_skill_1"),
    "skill_data": ("skill_id", "skill_id", "action_1", "skill_cast_time"),
    "skill_action": ("action_id", "action_id", "action_type", "action_detail_1"),
    "labyrinth_skill_action_replace": ("action_id", "action_id", "action_type"),
    "resist_data": ("resist_status_id", "resist_status_id"),
}
EXCLUDED = {"name", "comment", "unit_name", "icon_type", "description", "level_up_disp"}


def _rows(db, table, ids, omitted):
    if not ids:
        return {}
    if len(ids) > 5000 or any(type(i) is not int or i <= 0 for i in ids):
        raise ValueError("关联编号或数量异常")
    key, pk, *required = TABLES[table]
    if not db.execute(
        "SELECT 1 FROM pragma_table_list WHERE schema='main' AND type='table' AND name=?", (table,)
    ).fetchone():
        raise ValueError(f"缺少 {table}")
    found = {}
    keys = sorted(ids)
    for pos in range(0, len(keys), 400):
        chunk = keys[pos : pos + 400]
        rows = db.execute(
            f"SELECT * FROM {table} WHERE {key} IN ({','.join('?' * len(chunk))}) LIMIT 5001", chunk
        )
        cols = [d[0] for d in rows.description]
        if not {pk, key, *required}.issubset(cols):
            raise ValueError(f"{table} 字段不足")
        keep = [k for k in cols if k not in EXCLUDED and re.fullmatch("[a-z][a-z0-9_]{0,39}", k)]
        if set(cols) - EXCLUDED - set(keep):
            omitted.add(table)
        for r in rows:
            if type(r[pk]) is not int or r[pk] in found or len(found) >= 5000:
                raise ValueError(f"{table} 编号或行数异常")
            if any(type(r[k]) not in (int, float) or not math.isfinite(r[k]) for k in keep):
                raise ValueError(f"{table} 存在非数值字段")
            found[r[pk]] = {k: r[k] for k in keep}
    if table != "labyrinth_skill_action_replace" and ids - {r[key] for r in found.values()}:
        raise ValueError(f"{table} 缺少关联行")
    return found


def _group(db, units, resists):
    data = {}
    omitted = set()
    for table in ("unit_enemy_data", "unit_attack_pattern", "unit_skill_data"):
        data[table] = _rows(db, table, units, omitted)
    skill_ids = {
        v for item in data["unit_skill_data"].values() for k, v in item.items() if k != "unit_id" and v
    }
    data["skill_data"] = _rows(db, "skill_data", skill_ids, omitted)
    actions = {
        v for item in data["skill_data"].values() for k, v in item.items() if k.startswith("action_") and v
    }
    for name in ("skill_action", "labyrinth_skill_action_replace"):
        data[name] = _rows(db, name, actions, omitted)
    data["resist_data"] = _rows(db, "resist_data", resists, omitted)
    return {"tables": data, "omitted": sorted(omitted)}


def read(db, cat, slots):
    result = {}
    areas = {
        "enemies": [e for i, q in cat.quests.items() if q["quest_type"] in (3, 4) for e in cat.party(i)],
        "effects": [cat.enemies[r[k]] for r in cat.modifiers.values() for k in slots if r.get(k)],
    }
    for scope, rows in areas.items():
        try:
            result[scope] = _group(
                db,
                {r["unit_id"] for r in rows},
                {r["resist_status_id"] for r in rows if r.get("resist_status_id")},
            )
        except (ValueError, sqlite3.Error, TypeError, IndexError, KeyError) as exc:
            # 旧库可能未标识全部字段，保留已经校验过的关卡表，明确显示比较范围。
            result[scope] = {"error": str(exc)[:120]}
    return result


def compare(cn, jp):
    out = {}
    for scope in ("enemies", "effects"):
        a, b = cn[scope], jp[scope]
        if "error" in a or "error" in b:
            out[scope] = {"error": a.get("error") or b.get("error")}
            continue
        rows = {}
        for table in TABLES:
            left, right = a["tables"][table], b["tables"][table]
            common = left.keys() & right.keys()
            changed = {}
            for i in sorted(common):
                x, y = left[i], right[i]
                # 仅一侧有的非零值也记录。另一侧可能缺列，不能推断为零。
                diff = sorted(
                    k for k in x.keys() | y.keys() if x.get(k) != y.get(k) and (x.get(k) or y.get(k))
                )
                if diff:
                    changed[i] = diff
            rows[table] = dict(
                shared=len(common),
                changed=changed,
                only_base=sorted(left.keys() - right.keys()),
                only_reference=sorted(right.keys() - left.keys()),
                columns_differ=any(left[i].keys() != right[i].keys() for i in common),
            )
        out[scope] = {"tables": rows, "omitted": sorted(set(a["omitted"] + b["omitted"]))}
    return out


def _skill_order(slot):
    if slot == "union_burst":
        return 0, "UB", "union_burst_level"
    if tag := re.fullmatch(r"main_skill_(\d+)", slot):
        return int(tag[1]), "技能 " + tag[1], "main_skill_lv_" + tag[1]
    return 100, slot, ""


def details(cat, qid):
    """单个关卡的技能与行动。展示直接引用及生效的黎明界替换，不猜测未命名列。"""
    scope = cat.combat["enemies"]
    if "error" in scope:
        return "无法读取技能关联。" + scope["error"]
    data = scope["tables"]
    out = []
    for e in sorted(cat.party(qid), key=lambda x: x != cat.main(qid)):
        uid = e["unit_id"]
        patterns = [r for k, r in sorted(data["unit_attack_pattern"].items()) if r["unit_id"] == uid]
        skills = []
        slots = data["unit_skill_data"][uid]
        for slot, skill in sorted(slots.items(), key=lambda pair: _skill_order(pair[0])):
            if not skill or slot == "unit_id":
                continue
            _, display, level = _skill_order(slot)
            source = data["skill_data"][skill]
            actions = [
                source[k]
                for k in sorted(
                    (z for z in source if re.fullmatch(r"action_\d+", z)), key=lambda z: int(z[7:])
                )
                if source[k]
            ]
            skills.append(
                dict(
                    slot=display,
                    skill=skill,
                    level=e.get(level),
                    cast=source["skill_cast_time"],
                    actions=[
                        data["labyrinth_skill_action_replace"].get(i) or data["skill_action"][i]
                        for i in actions
                    ],
                )
            )
        out.append(
            dict(
                id=e["enemy_id"],
                name=e["name"],
                unit=uid,
                model=data["unit_enemy_data"][uid]["prefab_id"],
                hp=e["hp"],
                resist=e.get("resist_status_id"),
                patterns=patterns,
                skills=skills,
            )
        )
    return out
