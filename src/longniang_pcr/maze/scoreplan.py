"""咲恋救济院难度 5 的后三家商店。只算决策，不操作游戏。

第五层按 200 分一档、10 金币一档做有限期动态规划。看得到的货架用实价，
未来货架沿用 shopplan 的随机模型。分数线和冲榜线分别计奖。已能保住的线
不能因刷新而丢掉。第四层把第五层战斗、事件、金币合在一起求期望。
第三层用同一套后续商店的平均边际价值。换公会、定价或非典型路线走原算法。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from . import shopplan as sp
from .score import score_if_cleared
from .guilds import SCORE_DEFAULT

UNIT = 200
RATE = 13 / 15
MAX_CASH = 34000
MAX_GAP = 24
# 第五层标准路线新增 6000 分，另有一个可变格。每一项是概率、分数、金币总增量。
# 斗技场给一件遗物和一名角色，不再加地图极难分。这里只是先验，不推断本局会出什么。
LAST = (
    (0.22, 6400, 4200),
    (0.13, 6000, 4600),
    (0.10, 6400, 4700),
    (0.07, 6400, 4200),
    (0.10, 6000, 6150),
    (0.03, 6800, 4800),
    (0.12, 6600, 6050),
    (0.15, 6600, 6370),
    (0.08, 6600, 6660),
)
# 三店离店到四店进店，含三层首领。缺失第四层商店时不采用这个模型。
MIDDLE = ((0.20, 8000), (0.30, 8600), (0.20, 9300), (0.30, 10300))
# 走过第二格后，两个极难合计 3600 金币减去每秒 15。这里估 32～68 秒。
FIGHTS = ((0.2, 2580), (0.6, 2880), (0.2, 3120))


@dataclass(frozen=True)
class Goals:
    gap: int
    pass_bonus: int
    peak_bonus: int

    def utility(self, a):
        return a[0] + self.pass_bonus * a[1] + self.peak_bonus * a[2]


def target(mode: str, settle: int, peak: int, base: int, max_units: int):
    """只保留本段尚未达到、理论上还可能达到的线。实际结算始终由地图流程决定。"""
    lower = max(0, -(-(settle - base) // UNIT))
    upper = max(0, -(-(peak - base) // UNIT)) if mode == "record" and peak > settle else 0
    lower = lower if lower <= max_units else 0
    upper = upper if upper <= max_units else 0
    if lower and upper and upper - lower <= MAX_GAP:
        return Goals(upper - lower, 1200, 3200), upper
    if lower:
        return Goals(0, 1200, 0), lower
    if upper:
        return Goals(0, 0, 3200), upper
    return Goals(0, 0, 0), 0


def _front(goods):
    """每个可购分值只留最低价的组合。价格相同时保持原顺序。"""
    out = {}
    for cost, points, which in sp._combos(goods):
        u = points // UNIT
        if u not in out or cost < out[u][0]:
            out[u] = cost, which
    least = float("inf")
    for u in sorted(out, reverse=True):
        cost, which = out[u]
        if cost < least:
            yield u, cost, which
            least = cost


def _guaranteed(front, after):
    """给定可见货架，未来每次刷新都遇到最贵货架时仍能买到的档数。"""
    best = np.zeros_like(after)
    for u, cost, _ in front:
        d = -(-cost // sp.STEP)
        if d < len(best):
            np.maximum(best[d:], after[: len(best) - d] + u, out=best[d:])
    return best


def _protect(goals, k, can):
    # 能保高线就保高线，否则保护结算线。k 可以是一列向量。
    low = np.maximum(0, k - goals.gap) if goals.pass_bonus else 0
    bound = np.where(can >= low, low, 0)
    if goals.peak_bonus:
        bound = np.where(can >= k, k, bound)
    return bound


def _batch(front, future, sure, goals, protect=True):
    """同时求所有差额和预算下的最优方案。三张表记录期望分、过线概率、冲榜概率。"""
    _, nr, nc = future.shape
    k = np.arange(nr)[:, None]
    guaranteed = _guaranteed(front, sure)
    keep = (
        _protect(goals, k, guaranteed)
        if protect and (goals.peak_bonus or goals.pass_bonus)
        else np.zeros((1, nc), dtype=int)
    )
    best = np.full((nr, nc), -np.inf)
    out = np.zeros_like(future)
    for u, cost, _ in front:
        d = -(-cost // sp.STEP)
        if d >= nc:
            continue
        cand = future[:, np.maximum(0, k[:, 0] - u), : nc - d].copy()
        cand[0] += u * UNIT
        utility = goals.utility(cand)
        better = (utility > best[:, d:] + 1e-7) & (sure[: nc - d] + u >= keep[:, d:])
        np.copyto(best[:, d:], utility, where=better)
        np.copyto(out[:, :, d:], cand, where=better)
    return out, guaranteed


@dataclass
class Table:
    expected: np.ndarray
    sure: np.ndarray


def _shift(tab: Table, cost: int, leave: Table, goals: Goals) -> Table:
    """这一批买完后可以离开或刷新。平手时离开。"""
    d = cost // sp.STEP
    v = leave.expected.copy()
    g = leave.sure.copy()
    go = tab.expected[:, :, :-d]
    use = goals.utility(go) > goals.utility(v[:, :, d:]) + 1e-7
    np.copyto(v[:, :, d:], go, where=use)
    g[d:] = np.maximum(g[d:], tab.sure[:-d])
    return Table(v, g)


class Market:
    def __init__(self, goals, area, leave, shelves):
        self.goals, self.area, self.leave = goals, area, leave
        self.tables = {}
        self.continue_at = {}
        after = leave
        fronts = [(p, list(_front(goods))) for p, goods in shelves]
        for r in (2, 1, 0):
            self.continue_at[r] = after
            avg = np.zeros_like(after.expected)
            sure = np.full_like(after.sure, 100)
            for prob, front in fronts:
                v, g = _batch(front, after.expected, after.sure, goals, area == 5)
                avg += v * prob
                np.minimum(sure, g, out=sure)
            # 四店之后还要过图。未来商品的保底只适用于最后一家店。
            if area != 5:
                sure.fill(0)
            self.tables[r] = Table(avg, sure)
            if r:
                after = _shift(self.tables[r], sp.REFRESH_COSTS[r - 1], leave, goals)

    def value(self, needed, coins):
        a = self.tables[0].expected
        return a[:, min(needed, a.shape[1] - 1), min(coins // sp.STEP, a.shape[2] - 1)]

    def decide(self, goods, coins, needed, refreshes=0, can_refresh=True):
        """实价单步决策。每次购买确认后，都从实际余额、已购列表重新算。"""
        can = can_refresh and refreshes < 2
        after = self.continue_at[refreshes] if can else self.leave
        goals = self.goals
        front = [(u, c, w) for u, c, w in _front(goods) if c <= coins]

        def at(cash):
            return min(cash // sp.STEP, len(after.sure) - 1)

        always = max(u + int(after.sure[at(coins - c)]) for u, c, w in front)
        keep = int(_protect(goals, needed, always)) if self.area == 5 else 0

        def rank(u, c, which):
            left = at(coins - c)
            k = min(max(needed - u, 0), after.expected.shape[1] - 1)
            v = after.expected[:, k, left].copy()
            v[0] += u * UNIT
            safe = u + int(after.sure[left]) >= keep
            return (safe, round(float(goals.utility(v)), 6), u, -c), v

        u, cost, which = max(front, key=lambda item: rank(*item)[0])
        _, v = rank(u, cost, which)
        plan = sorted(which, key=lambda kn: (kn[0].rate, kn[0].price))
        left = coins - cost
        k = min(max(needed - u, 0), after.expected.shape[1] - 1)
        again = (
            can
            and left >= sp.REFRESH_COSTS[refreshes]
            and goals.utility(after.expected[:, k, at(left)])
            > goals.utility(self.leave.expected[:, k, at(left)]) + 1e-7
        )
        why = f"这批可拿 {u * UNIT:,} 分，留 {left:,} 金币" + ("再刷新" if again else "离店")
        if self.area == 5 and keep > 0:
            why += f"，按当前货架和刷新规则可保住至少 {keep * UNIT:,} 分"
        act = "buy" if plan else "refresh" if again else "leave"
        return sp.Choice(act, plan[0][0] if plan else None, list(plan), float(v[0]), why)


@lru_cache(maxsize=5)
def last_market(goals: Goals) -> Market:
    rows = 1 if not (goals.peak_bonus or goals.pass_bonus) else 26 + goals.gap
    cols = MAX_CASH // sp.STEP + 1
    values = np.zeros((3, rows, cols))
    values[1, : goals.gap + 1] = 1
    values[2, 0] = 1
    return Market(goals, 5, Table(values, np.zeros(cols, dtype=int)), sp.refresh_shelves(False, 5, RATE))


@lru_cache(maxsize=3)
def fourth_market(goals: Goals) -> Market:
    last = last_market(goals).tables[0].expected
    # 第五层的可变格加两场极难最多 34 档。四店每页六件遗物和两个印记，共三页。
    rows = last.shape[1] + 34 + 3 * 14 if last.shape[1] > 1 else 1
    cols = (MAX_CASH - 7000) // sp.STEP + 1
    values = np.zeros((3, rows, cols))
    for prob, points, money in LAST:
        idx = np.clip(np.arange(rows) - points // UNIT, 0, last.shape[1] - 1)
        a = money // sp.STEP
        values += prob * last[:, idx, a : a + cols]
        values[0] += prob * points
    return Market(goals, 4, Table(values, np.zeros(cols, dtype=int)), sp.refresh_shelves(True, 4, RATE))


@lru_cache(maxsize=1)
def third_future():
    """三店预算不固定。四店以后按中性期望算，尾端截断只影响极富余的局面。"""
    last = last_market(Goals(0, 0, 0)).tables[0].expected[0, 0]
    size = MAX_CASH // sp.STEP + 1
    grid = np.arange(size)
    f4 = sum(p * last[np.minimum(grid + money // sp.STEP, size - 1)] for p, _, money in LAST)
    v = sp.Planner(MAX_CASH, RATE, area=4, trap=True, F=f4).fresh_value()
    return sum(p * v[np.minimum(grid + money // sp.STEP, size - 1)] for p, money in MIDDLE)


def enabled(s, opts, cfg):
    return (
        getattr(opts, "score_mode", "original") in ("steady", "record")
        and s.guild == SCORE_DEFAULT
        and not s.history_unseen
        and not s.took_over
        and cfg.get("difficulty", 5) == 5
        and cfg.get("shop", {}).get("buy", True)
    )


def typical(items, area):
    """整页核对折扣、商品数量与种类。已经买过的商品在 catalog 里仍保留原价。"""
    expected = {3: (3, 3, 0), 4: (6, 2, 1), 5: (3, 2, 1)}
    kinds = [it[0] for it in items]
    counts = tuple(kinds.count(k) for k in ("relic", "random", "choose"))
    if expected.get(area) != counts or sum(counts) != len(items):
        return False
    stars = []
    for kind, s, _series, _role, price, state in items:
        if state not in ("buy", "poor", "sold") or not price:
            return False
        if kind == "relic":
            if s not in (1, 2, 3, 4):
                return False
            stars.append(s)
        if sp.price_of(kind, s if kind == "relic" else None, RATE) != price:
            return False
    return sorted(stars) == [3, 4, 4, 4, 4, 4] if area == 4 else max(stars) < 4


def current_score(s):
    if s.hud.chars is None or s.hud.relics is None:
        return None
    return score_if_cleared(s.hud.chars, s.hud.relics, s.moves.count("normal"), s.moves.count("extreme"))


def shop_choice(s, opts, cfg, visit, items, goods, coins, can, factor):
    """无适用数据返回 None，原商店照常接管。只在离店后地图上的角色数、遗物数才会更新。"""
    if (
        not enabled(s, opts, cfg)
        or factor is None
        or abs(factor - RATE) > 0.002
        or not typical(items, s.area)
        or coins is None
        or not 0 <= coins <= MAX_CASH
        or visit.refreshes not in (0, 1, 2)
        or any(not it or it[0] not in sp.POINTS for it in visit.bought)
        or cfg.get("shop", {}).get("refresh_max", 600) < 600
        or len(s.moves) != {3: 16, 4: 24, 5: 30}.get(s.area)
        or s.moves[-1] != "shop"
        or not s.synced
        or any(k in (None, "unknown") for k in s.moves)
        or (s.area == 4) != sp.is_trap(items)
    ):
        return None
    if s.area == 3:
        if (
            visit.planner is None
            or not getattr(visit.planner, "scored", False)
            or visit.planner.n <= coins // sp.STEP
        ):
            visit.planner = sp.Planner(coins, factor, area=3, F=third_future())
            visit.planner.scored = True
        return visit.planner.decide(goods, coins, visit.refreshes, can)
    if s.area == 4 and coins > MAX_CASH - 7000:
        return None
    base = current_score(s)
    if base is None:
        return None
    base += sum(sp.POINTS[item[0]] for item in visit.bought)
    goals, k = target(opts.score_mode, opts.settle, opts.peak_score, base, 24 if s.area == 5 else 96)
    market = last_market(goals) if s.area == 5 else fourth_market(goals)
    return market.decide(goods, coins, k, visit.refreshes, can)


@lru_cache(maxsize=256)
def optimistic_costs(visible: tuple[tuple[int, ...], ...] = ()):
    """至少再拿 n 个 200 分所需的最低进店本金。每个元组为一页三件遗物的星数。

    已见页用实价，未来页全按一星。即使已翻页，也允许回头重选之前每页的商品，
    并把未开放自动购买的选择印记算作能招一人。这只用于证明分数够不到。
    """
    if len(visible) > 3 or any(len(row) != 3 or any(s not in (1, 2, 3) for s in row) for row in visible):
        raise ValueError("末店每批应有三件一至三星遗物，最多三批")
    prices = [10**9] * 28
    known = [sp.price_of("relic", star, RATE) for row in visible for star in row]
    random_price = sp.price_of("random", None, RATE)
    choose_price = sp.price_of("choose", None, RATE)
    for pages in range(max(1, len(visible)), 4):
        relics = sorted(known + [sp.price_of("relic", 1, RATE)] * (3 * (pages - len(visible))))
        cost = sum(sp.REFRESH_COSTS[:pages - 1])
        for count in range(len(relics) + 1):
            if count:
                cost += relics[count - 1]
            for marks in range(2 * pages + 1):
                for choose in range(pages + 1):
                    u = 2 * count + marks + choose
                    prices[u] = min(prices[u], cost + random_price * marks + choose_price * choose)
    return tuple(min(prices[i:]) for i in range(len(prices)))


def optimistic(coins: int, visible: tuple[tuple[int, ...], ...] = ()):
    return UNIT * max((i for i, c in enumerate(optimistic_costs(visible)) if c <= coins), default=0)


def can_abort_fifth(opts, cfg) -> bool:
    return bool(opts.abort_early == "on" and opts.spend and opts.settle
                and int(cfg.get("abort_area_min") or 5) <= 5 <= int(cfg.get("abort_area_max") or 5))


@dataclass(frozen=True)
class ShopEntry:
    moves: tuple[str, ...]
    chars: int
    relics: int
    coins: int
    base: int


@dataclass(frozen=True)
class Forecast:
    base: int
    mean: int
    upper: int
    probability: float
    fights: int
    budget: int


def forecast(base: int, coins: int, fights: int, want: int):
    """可变格的奖励已入账。base 包含固定路线剩余的战斗、角色、遗物分。"""
    assert fights in (0, 1, 2) and coins >= 0
    k = max(0, -(-(want - base) // UNIT))
    market = last_market(Goals(0, 1200, 0))
    estimate = sum(p * market.value(k, coins + int(inc * fights / 2)) for p, inc in FIGHTS)
    budget = coins + fights * 1800
    upper = base + optimistic(budget)
    return Forecast(
        base,
        int(round(base + estimate[0])),
        upper,
        min(1.0, max(0.0, float(estimate[1]))) if upper >= want else 0.0,
        fights,
        budget,
    )


def on_route(s, route, want: int):
    """只在熟悉的第五层尾段，按剩余两场/一场/零场极难更新。"""
    if (
        s.area != 5
        or s.col not in (2, 3, 4, 5)
        or len(s.moves) != 24 + s.col
        or s.area_moves != s.moves[24:]
        or s.area_moves[0] != "normal"
        or s.area_moves[1] not in ("relic", "event")
        or s.moves.count("boss") != 1
        or not route.ok
        or route.unsure
        or route.dead_end
        or s.hud.coins is None
        or s.moves.count("normal") != 6
        or s.moves[:24].count("extreme") != 4
        or any(k not in ("normal", "extreme", "mark", "relic", "event", "shop", "boss") for k in s.moves)
        or not 0 <= s.hud.coins <= MAX_CASH - 3600
        or not s.synced
    ):
        return None
    tail = ["extreme", "relic", "extreme", "shop", "boss"]
    if s.area_moves[2:] + list(route.kinds) != tail:
        return None
    base = current_score(s)
    if base is None:
        return None
    fights = route.kinds.count("extreme")
    return forecast(base + 2600 * fights + 400 * route.kinds.count("relic"), s.hud.coins, fights, want)


def event_swap(original, alternative):
    """只允许同长度、同战斗、同商店和遗物的印记→事件替换。"""
    a, b = original.kinds, alternative.kinds
    return (
        original.ok
        and alternative.ok
        and not original.unsure
        and not alternative.unsure
        and None not in a
        and None not in b
        and len(a) == len(b)
        and b.count("event") > a.count("event")
        and all(a.count(k) == b.count(k) for k in set(a + b) - {"mark", "event"})
    )
