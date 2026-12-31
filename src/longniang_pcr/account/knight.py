"""公主骑士强化和职能精通：扫描读到的 → PCRCalculator 要的四个字段。

- 属性等级：页面上直接写着五个数（火水风光暗 = 属性编号 1～5）。
- 属性技能、大师技能：页面上读不出每个节点几级。「大师技能」页的「强化详情」写着五个属性各加了多少，
  拿国服数据库里每页属性技能、每个大师技能节点的加成去凑这几个合计，凑得一模一样的就是点了哪些节点。
  这只是对账（反推点了几个节点），不算任何角色面板。无法确认的项目沿用旧档。
- 职能精通：八个职能、每个职能四个槽都点开读（等级、强化阶段的星数）；没读到的槽才按读到的那几个槽里最低的写（结果里写明）。
- 大师技能点了几个：核对大师技能页的「强化数」和「强化任务」里的「情况 a/b」；
  属性技能点了几页仍按「强化详情」的合计对账（合计是页面上的原数，对上了就是一模一样）。属性技能树那一页从上到下拖着看一遍，
  只用来查有没有没点满的节点（一页一百多个节点，读字常漏几个标签，按标签数不出点了哪些）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from longniang_pcr.sim.gamedata import GameData

ELEMENTS = ("火", "水", "风", "光", "暗")                 # 属性编号 1～5（数据库 talent 表）
# 「强化详情」上的项目 → 参数编号、页面上显示的数和数据库里的数的比例（1～7 号的数据库值是万分之一，页面上写百分数）
DETAIL_PARAMS = {"HP": (1, 0.01), "物理攻击力": (2, 0.01), "物理防御力": (3, 0.01), "魔法攻击力": (4, 0.01),
                 "魔法防御力": (5, 0.01), "物理暴击": (6, 0.01), "魔法暴击": (7, 0.01), "技能值上升": (14, 1.0),
                 "物理暴击伤害": (100, 1.0), "魔法暴击伤害": (101, 1.0),
                 "物理造成伤害": (102, 1.0), "魔法造成伤害": (103, 1.0), "属性加成": (104, 0.01)}
TOLERANCE = 0.06                                         # 页面上只显示到小数点后一位


@dataclass
class KnightFit:
    talent_levels: dict[int, int] = field(default_factory=dict)
    talent_nodes: dict[int, int] = field(default_factory=dict)
    master_nodes: dict[int, int] = field(default_factory=dict)
    role_mastery: dict[int, tuple[int, int]] = field(default_factory=dict)
    pages: int | None = None                  # 属性技能按满了几页写的（None = 这一项没读，沿用上一份）
    masters: int | None = None                # 大师技能按点了几个写的
    exact: bool = False                       # 强化详情对上账了
    notes: list[str] = field(default_factory=list)


def tree_nodes(gd: GameData, pages: int) -> dict[int, int]:
    """前 pages 页的属性技能节点全部满级。"""
    return {n: top for n, (page, top) in sorted(gd.talent_nodes.items()) if page <= pages and top > 0}


def master_nodes(gd: GameData, count: int) -> dict[int, int]:
    """大师技能是一条链：按节点编号点了前 count 个。"""
    return {n: gd.master_nodes[n] for n in sorted(gd.master_nodes)[:max(0, count)] if gd.master_nodes[n] > 0}


def role_mastery(gd: GameData, slot: int, enhance: int) -> dict[int, tuple[int, int]]:
    return {m: (int(slot), int(enhance)) for m in gd.mastery_ids}


def predicted(gd: GameData, pages: int, masters: int) -> dict[int, dict[int, int]]:
    """点了前 pages 页属性技能、前 masters 个大师技能时，五个属性各加多少（属性 → 参数 → 数据库里的数）。"""
    out: dict[int, dict[int, int]] = {}
    sources = [gd.talent_bonus.get(p, {}) for p in range(1, pages + 1)] + list(gd.master_bonus[:masters])
    for src in sources:
        for e, params in src.items():
            row = out.setdefault(e, {})
            for k, v in params.items():
                row[k] = row.get(k, 0) + v
    return out


def matches(gd: GameData, details: dict[str, dict[str, float]], pages: int, masters: int) -> bool:
    got = predicted(gd, pages, masters)
    seen = 0
    for el, rows in details.items():
        if el not in ELEMENTS:
            continue
        e = ELEMENTS.index(el) + 1
        for label, value in rows.items():
            if label not in DETAIL_PARAMS:
                continue
            param, scale = DETAIL_PARAMS[label]
            if abs(got.get(e, {}).get(param, 0) * scale - float(value)) > (TOLERANCE if scale < 1 else 0.5):
                return False
            seen += 1
    return seen > 0


def fit(gd: GameData, read: dict[str, Any] | None) -> KnightFit:
    """read：扫描读到的「公主骑士强化」四页（scanpages.Pages.knight 的结果）。没读的项目在结果里留空（沿用上一份）。"""
    out = KnightFit()
    if not read:
        return out
    levels = read.get("属性等级") or {}
    if levels:
        out.talent_levels = {ELEMENTS.index(k) + 1: int(v) for k, v in levels.items() if k in ELEMENTS}
    tree = read.get("属性技能")
    tree_pages = None
    if tree:
        tree_pages = int(tree["page"]) if tree.get("full") else max(0, int(tree["page"]) - 1)
    walked = read.get("属性技能树") or {}
    if walked.get("labels") and walked.get("page") and walked["page"] == walked.get("pages"):
        tree_pages = int(walked["pages"]) if not walked.get("partial") else int(walked["page"]) - 1
    details = read.get("强化详情") or {}
    pages_max = max(gd.talent_bonus) if gd.talent_bonus else 0
    limit = len(gd.master_bonus)
    mission = read.get("大师技能个数")
    mission = mission if type(mission) is int and 0 <= mission <= limit else None
    progress = read.get("大师技能进度")
    direct = None
    if (isinstance(progress, (tuple, list)) and len(progress) == 2 and progress[1] == limit
            and type(progress[0]) is int and 0 <= progress[0] <= limit):
        direct = progress[0]
    masters_read = mission if mission is not None else direct
    source = "强化任务" if direct is None else "大师技能页" if mission is None else "大师技能页和强化任务"
    if direct is not None and mission is not None and direct != mission:
        out.notes.append(f"大师技能页读到 {direct}，强化任务读到 {mission}，改用强化详情核对。")
        masters_read = None
    if masters_read is not None:
        found = [(p, masters_read) for p in range(pages_max + 1) if details and matches(gd, details, p, masters_read)] \
            if details and gd.talent_bonus else []
    else:
        found = [(p, m) for p in range(pages_max + 1) for m in range(limit + 1)
                 if details and matches(gd, details, p, m)] if details and gd.talent_bonus else []
    if len(found) == 1:
        pages, masters = found[0]
        out.pages, out.masters, out.exact = pages, masters, True
        via = f"（{source}）" if masters_read is not None else ""
        out.notes.append(f"公主骑士强化的详情已核对，属性技能满了 {pages} 页，大师技能点了 {masters} 个{via}。")
        if tree_pages is not None and tree_pages != pages:
            out.notes.append(f"属性技能那一页看着是满了 {tree_pages} 页，和对账的 {pages} 页不一样，按对账的写。")
    else:
        out.pages, out.masters = tree_pages, masters_read
        why = "未读到强化详情" if not details else "强化详情未能唯一确定节点数"
        tree_note = f"属性技能按技能树满 {tree_pages} 页记录" if tree_pages is not None else "属性技能保留原记录"
        master_note = f"大师技能按{source}的 {masters_read} 个记录" if masters_read is not None else "大师技能保留原记录"
        out.notes.append(f"{why}，{tree_note}，{master_note}。")
    if out.pages is not None:
        out.talent_nodes = tree_nodes(gd, out.pages)
    if out.masters is not None:
        out.master_nodes = master_nodes(gd, out.masters)
    tree = read.get("属性技能树") or {}
    if tree:
        if not tree.get("labels"):
            out.notes.append("属性技能树没有读到节点等级，无法确认是否点满。")
        elif tree.get("partial"):
            out.notes.append(f"属性技能树第 {tree.get('page')} 页从上到下看了 {tree.get('frames')} 屏，看到 {tree.get('partial')} 个没点满的节点"
                             f"（{'、'.join(f'{a}/{b}' for a, b in tree.get('partial_labels') or [])}）。")
        else:
            out.notes.append(f"属性技能树第 {tree.get('page')}/{tree.get('pages')} 页从上到下看了 {tree.get('frames')} 屏、读到 {tree.get('labels')} 个节点标签，"
                             "没有没点满的。")
    slots_read = read.get("职能精通各槽") or {}
    role = read.get("职能精通")
    if slots_read:
        out.role_mastery, missing = role_mastery_read(gd, slots_read, role)
        n = sum(1 for v in slots_read.values() for s in v if s)
        levels = sorted({(s["等级"], s["强化"]) for v in slots_read.values() for s in v if s})
        out.notes.append(f"职能精通：{len(slots_read)} 个职能、{n} 个槽逐个读了（等级、强化阶段：{'、'.join(f'{a} 级 ★{b}' for a, b in levels)}）"
                         + (f"；没读到的 {missing} 个槽按读到的里最低的写" if missing else "") + "。")
    elif role:
        out.role_mastery = role_mastery(gd, int(role["槽位等级"]), int(role["强化"]))
        out.notes.append(f"职能精通只看了打开时显示的那一个职能（槽位 {role['槽位等级']} 级、强化 {role['强化']}），别的职能按一样的写。")
    return out


ROLE_ORDER = ("攻击型", "破防型", "增益型", "减益型", "强化型", "治疗型", "坦克型", "干扰型")    # 职能编号 1～8（和职能精通页签的顺序一样）


def role_mastery_read(gd: GameData, slots_read: dict[str, list], role: dict[str, Any] | None) -> tuple[dict[int, tuple[int, int]], int]:
    """逐个槽读到的职能精通 → {mastery_id: (等级, 强化阶段)}。mastery_id = 10000 + 职能编号 × 100 + 槽（1～4：左上、右上、左下、右下）。
    没读到的槽按读到的里最低的写，返回（结果, 没读到的槽数）。"""
    got: dict[int, tuple[int, int]] = {}
    for name, slots in slots_read.items():
        if name not in ROLE_ORDER:
            continue
        rid = ROLE_ORDER.index(name) + 1
        for k, s in enumerate(slots or [], start=1):
            if s:
                got[10000 + rid * 100 + k] = (int(s["等级"]), int(s["强化"]))
    low = min(got.values()) if got else ((int(role["槽位等级"]), int(role["强化"])) if role else (0, 0))
    out, missing = {}, 0
    for m in gd.mastery_ids:
        if m in got:
            out[m] = got[m]
        else:
            out[m] = low
            missing += 1
    return out, missing


def from_old_config(gd: GameData, cfg: dict[str, Any]) -> KnightFit:
    """龙娘pcr2 的 Box 里「公主骑士」那一段 → 四个字段（开发时把旧账号数据转过来用）。"""
    out = KnightFit()
    levels = cfg.get("属性等级") or {}
    out.talent_levels = {ELEMENTS.index(k) + 1: int(v) for k, v in levels.items() if k in ELEMENTS}
    tree = cfg.get("属性技能") or {}
    if tree:
        out.pages = int(tree.get("页数", 0))
        out.talent_nodes = tree_nodes(gd, out.pages)
        if int(tree.get("等级", 5)) < 5:
            out.notes.append("旧 Box 里属性技能写的不是满级，这里按满级的整页写了。")
    master = cfg.get("大师技能") or {}
    out.masters = int(master.get("个数", 0))
    out.master_nodes = master_nodes(gd, out.masters)
    role = cfg.get("职能精通") or {}
    if role:
        out.role_mastery = role_mastery(gd, int(role.get("槽位等级", 0)), int(role.get("强化", 0)))
    return out
