"""一个区域的地图和寻路（纯计算，不碰画面）。

寻路只有一种算法：给每条走得通的路线算整层的得分期望（路上每个格子值多少分加起来），走期望最高的那条；一样高取靠上的。
勾了重开选项时，那个选项同时是路线的硬条件：先在满足条件的路线里按期望挑，没有满足条件的路线才交给流程重开。
格子的分值见 TILE_VALUES（难度 5 的最终分数），可以在设置的 maze.route_values 里改；商店按手里的金币现算。
"""
from __future__ import annotations

from dataclasses import dataclass, field

ROW_NAMES = {240: "上", 316: "上", 416: "中", 516: "下", 592: "下"}
KIND_NAMES = {"normal": "普通", "extreme": "极难", "boss": "首领", "mark": "印记", "relic": "遗物", "event": "事件", "shop": "商店",
              None: "非战斗"}
# 每种格子值多少分 = 游戏分口径（原始分 ×2），不含「走一格本身」的 200。
# 为什么不含那 200：一个区域内每条路线都是每层走一格、层数固定，常数在比较里会整体抵消。
# 每一格给什么，是拿 8 局日志里 hud 的差值一格一格量出来的中位数（不是估的）：
#   普通格   = 普通战 200 + 1 名角色 200 + 金币 1,230 折 280（/4.4）= 680
#   极难格   = 极难战 2,000 + 1 名角色 200 + 1 个遗物 400 + 金币 1,425 折 324 = 2,924
#   印记格   = 3 名角色 600（14 次实测全是 +3 角色）
#   遗物格   = 1 个遗物 400
#   事件格   = 12 次实测的均值：2 角色 445 / 1 遗物 400 / 3,000 金币 682 / 500 金币 114 …，均值 594
#   首领格   = 2 名角色 + 1 个遗物 + 1 场首领战，但首领格每条路都过，不参与比较，按 0 算
#   商店格   = 见 shop_value（区域 3、4、5 合流点；只有区域 2 能选）
# 分数公式（游戏里逐项加的，按真机结算逐项核对过）：
#   2×(100×格数 + 500×区域 + 100×角色 + 200×遗物 + 100×普通战 + 1000×极难战 + 1500×首领)
TILE_VALUES = {"normal": 680, "extreme": 2924, "boss": 0, "mark": 600, "relic": 400, "event": 594, "shop": "auto", "unknown": 250}
SHOP_RATE = 4.4            # 商店里划算的东西平均每 1 分要这么多金币（A/B 实测：3.81 反而更差，见 _probe/ab_A.md）
SHOP_CAP = 13700           # 一家商店连更新两次，划算的东西全买下来大约要这么多金币
SHOP_EARLY_MAX = 350      # 区域 2 的商店最多算这么多（2026-12-13：原来压到 350，等于永远排在遗物格后面，实测漏分）
SHOP_CONFLUENCE = 5.0      # 区域 3、4、5 的商店在合流点上（必过），只留这么点偏好，不跟别的格子比大小


def row_name(ly: int) -> str:
    """行高 → 上 / 中 / 下（取最近的一行；只用来写日志）。"""
    return ROW_NAMES[min(ROW_NAMES, key=lambda y: abs(y - ly))]


def shop_value(coins: int | None, area: int) -> float:
    """路过一家商店大约值多少分。

    区域 3、4、5 的商店都在合流点上：每一条路都会经过它，买不买是商店自己的事（买了必是正收益），
    所以它不该参与「这条路线比那条路线好」的比较，只留 SHOP_CONFLUENCE 这么一点偏好。
    区域 2 是唯一真能选的：进商店＝用金币换分，绕过去走遗物格＝不花钱拿分。
    金币是这一局分值的瓶颈（区域 3、4、5 三家店的容量加起来远超一局能赚到的金币），所以在哪家店花
    换算率一样，先花不亏；原来按 2.5 折算并压到 350，等于恒排在遗物格（400）后面，等于永远不进区域 2 的店，
    实测 5 局一次都没进过。现在按 SHOP_RATE 全价折算、只留 SHOP_EARLY_MAX 上限。
    """
    if area >= 3:
        return SHOP_CONFLUENCE
    if coins is None:
        return 200.0
    v = 0.25 * min(coins, SHOP_CAP) / SHOP_RATE
    return float(min(round(v), SHOP_EARLY_MAX))


def tile_values(overrides: dict | None, coins: int | None, area: int) -> dict[str, float]:
    """这一刻每种格子值多少分：默认值 + 设置里改的；商店写 "auto"（默认）时按金币和区域现算。"""
    raw = dict(TILE_VALUES)
    raw.update(overrides or {})
    out = {k: float(v) for k, v in raw.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    if "shop" not in out:
        out["shop"] = shop_value(coins, area)
    return out


@dataclass
class AreaMap:
    area: int = 0
    rows: dict[int, dict[int, str | None]] = field(default_factory=dict)       # 列号 → {行: 标签}；第 0 列是出发点
    seen: dict[int, set[int]] = field(default_factory=dict)                    # 列号 → 确实看到格子的行
    edges: dict[int, dict[tuple[int, int], float]] = field(default_factory=dict)   # 列号 c → {(c 列的行, c+1 列的行): 得分}
    last: int = 0                                                               # 最后一列的列号
    complete: bool = False                                                      # 看到了区域的尽头

    def set_tile(self, col: int, ly: int, label: str | None, seen: bool) -> None:
        self.rows.setdefault(col, {})
        if label or ly not in self.rows[col]:
            self.rows[col][ly] = label or self.rows[col].get(ly)
        if seen:
            self.seen.setdefault(col, set()).add(ly)
        self.last = max(self.last, col)

    def add_edges(self, col: int, scores: dict[tuple[int, int], float]) -> None:
        cur = self.edges.setdefault(col, {})
        for k, v in scores.items():
            cur[k] = max(v, cur.get(k, 0.0))

    def kind(self, col: int, ly: int) -> str | None:
        return self.rows.get(col, {}).get(ly)

    def extreme_cols(self) -> list[int]:
        return sorted(c for c, r in self.rows.items() if "extreme" in r.values())

    def nexts(self, col: int, ly: int, thr: float) -> list[int]:
        return sorted(lb for (la, lb), s in self.edges.get(col, {}).items() if la == ly and s >= thr and not self._crossed(col, la, lb, s, thr))

    def _crossed(self, col: int, la: int, lb: int, s: float, thr: float) -> bool:
        """这条线和一条得分更高的线交叉（一条往下斜、一条往上斜，叉成 X）：不算。游戏的地图上连线从来不交叉
        （19 局排查包 1217 个得分里，两条交叉的线都过线的只有两次，都是区域 5 第 2 列：往上斜的 1.0 是真的，往下斜的 0.79、0.80 是假的——
        真的那条从中间穿过、加上区域 5 背景里的紫色，把假的那条量高了；2026-12-06 排查包 145533 因此按假的线排了路线，走到跟前才发现过不去，少打一个极难）。
        两条一样高就都留着（走到跟前看哪格发光）。"""
        for (a2, b2), s2 in self.edges.get(col, {}).items():
            if (a2 - la) * (b2 - lb) < 0 and s2 >= thr and s2 > s:
                return True
        return False

    def crossed(self, thr: float) -> list[tuple[int, int, int, float]]:
        """因为和更高的线交叉而不算的线：[(列, 这一列的行, 下一列的行, 得分)]——写进记录用。"""
        return [(c, la, lb, s) for c, es in sorted(self.edges.items()) for (la, lb), s in sorted(es.items())
                if s >= thr and self._crossed(c, la, lb, s, thr)]

    def shown(self, c: int, thr: float) -> list[int]:
        """实见、有标记或有连线到达的格子。上下行占位符本身不代表存在一条路。"""
        r = self.rows.get(c, {})
        return sorted(ly for ly in r if ly in self.seen.get(c, set()) or r[ly]
                      or any(lb == ly and s >= thr for (_, lb), s in self.edges.get(c - 1, {}).items()))

    def describe(self, thr: float) -> list[str]:
        out = []
        for c in range(1, self.last + 1):
            r = self.rows.get(c, {})
            shown = self.shown(c, thr)
            tiles = "、".join(f"{row_name(ly)}={KIND_NAMES.get(r[ly], '？')}" for ly in shown) or "（没看清）"
            links = "；".join(f"{row_name(la)}→{'/'.join(row_name(lb) for lb in self.nexts(c, la, thr)) or '×'}"
                              for la in shown) if c < self.last else ""
            out.append(f"第 {c} 列：{tiles}" + (f"　｜去下一列：{links}" if links else ""))
        return out


@dataclass(frozen=True)
class Need:
    """重开选项给这个区域的路线加的硬条件（没勾就是空的）。数的都是「从现在往后的路上」还要踩到几个。"""
    marks: int = 0             # 还要踩到几个印记格（第一层没有双角色格就重开）
    no_shop: bool = False      # 不过商店，而且这个区域有极难时路上至少有一个（第二层不能既绕开商店又经过极难就重开）
    extremes: int = 0          # 还要踩到几个极难（第四层没有双极难就重开）

    def __bool__(self) -> bool:
        return bool(self.marks or self.no_shop or self.extremes)


@dataclass
class Route:
    path: list[tuple[int, int]]            # [(列号, 行)]，从下一列开始
    value: float = 0.0                     # 这条路上的格子一共值多少分
    ok: bool = True                        # 走得到尽头，而且勾了的条件都满足
    why: str = ""                          # ok 为假时：差在哪（写日志、告诉玩家）
    dead_end: bool = False                 # 从这里根本走不到尽头（地图多半没看准）：不是重开选项的事
    unsure: bool = False                   # 有没认出来的格子，条件满不满足说不准：按满足算，不为这个重开
    kinds: list[str | None] = field(default_factory=list)
    routes: int = 0                        # 一共比了几条走得通的路

    def row_for(self, col: int) -> int | None:
        return next((ly for c, ly in self.path if c == col), None)

    def text(self) -> str:
        return " → ".join(row_name(ly) + (f"({KIND_NAMES.get(k, '？')})" if k else "") for (_c, ly), k in zip(self.path, self.kinds))


def all_paths(m: AreaMap, col: int, starts: list[int], thr: float) -> list[list[tuple[int, int]]]:
    """从第 col 列的 starts 这几格出发、能走到最后一列的全部走法。一个区域最多 7 列、每列最多 3 格，全列出来也只有几百条。"""
    out: list[list[tuple[int, int]]] = []

    def go(c: int, ly: int, path: list[tuple[int, int]]) -> None:
        path = path + [(c, ly)]
        if c >= m.last:
            out.append(path)
            return
        for nb in m.nexts(c, ly, thr):
            go(c + 1, nb, path)

    for ly in sorted(starts):
        go(col, ly, [])
    return out


def _unmet(kinds: list[str | None], need: Need, has_extreme: bool, lenient: bool) -> str:
    """这条路差在哪（空字符串 = 都满足）。lenient：没认出来的格子按「可能正是要的那种」算。"""
    maybe = sum(k is None for k in kinds) if lenient else 0
    if need.marks and kinds.count("mark") + maybe < need.marks:
        return f"踩不到 {need.marks} 个印记格，最多 {kinds.count('mark')} 个"
    if need.no_shop:
        if "shop" in kinds:
            return "绕不开商店"
        if has_extreme and "extreme" not in kinds and not maybe:
            return "不过商店就走不到极难"
    if need.extremes and kinds.count("extreme") + maybe < need.extremes:
        return f"踩不到 {need.extremes} 个极难，最多 {kinds.count('extreme')} 个"
    return ""


def best_route(m: AreaMap, col: int, starts: list[int], thr: float, values: dict[str, float], need: Need = Need()) -> Route:
    """现在站在第 col−1 列，starts 是第 col 列里现在能走的行。返回得分期望最高的路线；need 是这个区域的硬条件。
    有满足条件的路：在它们里面挑期望最高的。没有：返回期望最高的那条，ok = False、why 写明差在哪，由流程决定重开。"""
    paths = all_paths(m, col, starts, thr)
    if not paths:
        return Route([], ok=False, dead_end=True, why="从这里走不到尽头（地图可能没看准）")
    has_extreme = any(c >= col for c in m.extreme_cols())

    def make(path: list[tuple[int, int]]) -> Route:
        kinds = [m.kind(c, ly) for c, ly in path]
        value = sum(values.get(k if k else "unknown", values.get("unknown", 0.0)) for k in kinds)
        return Route(path, value, kinds=kinds, routes=len(paths))

    def rank(r: Route) -> tuple[float, int]:
        return (r.value, -sum(ly for _c, ly in r.path))                       # 分一样取靠上的

    routes = [make(p) for p in paths]
    top = max(routes, key=rank)
    if not need:
        return top
    strict = [r for r in routes if not _unmet(r.kinds, need, has_extreme, False)]
    if strict:
        return max(strict, key=rank)
    loose = [r for r in routes if not _unmet(r.kinds, need, has_extreme, True)]
    if loose:                                                                  # 有没认出来的格子，说不准：不为这个重开
        best = max(loose, key=rank)
        best.unsure = True
        return best
    nearest = max(routes, key=lambda r: (_closeness(r.kinds, need), rank(r)))   # 离条件最近的那条：它差的就是这张图差的
    top.ok, top.why = False, _unmet(nearest.kinds, need, has_extreme, False)
    return top


def _closeness(kinds: list[str | None], need: Need) -> tuple[int, int, int]:
    """离满足条件有多近（只用来挑一句最贴切的「差在哪」）。"""
    return (min(kinds.count("mark"), need.marks), 0 if (need.no_shop and "shop" in kinds) else 1,
            min(kinds.count("extreme"), need.extremes or (1 if need.no_shop else 0)))
