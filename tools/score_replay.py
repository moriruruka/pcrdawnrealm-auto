"""离线比较历史可见货架、分数上限、路线替换和重复抽样。只写汇总，不连接游戏。"""

from __future__ import annotations
import argparse
from collections import Counter
from functools import lru_cache
import itertools
from itertools import product
import json
from pathlib import Path
import re
import sys
from statistics import mean

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from longniang_pcr.maze import score as SC, shopplan as sp
from longniang_pcr.maze.scoreplan import (
    RATE,
    Goals,
    UNIT,
    MAX_CASH,
    last_market,
    fourth_market,
    third_future,
    target,
    _front,
    _protect,
)

ROOT = Path(__file__).resolve().parents[1]
WANT, AIM = 51_000, 53_000
DELTA5 = SC.project(0, 0, 5, 4, 5) - SC.score_if_cleared(0, 0, 5, 4)


def ints(s):
    return [int(m.replace(",", "")) for m in re.findall(r"[0-9][0-9,]*", s)]


def read_log(f):
    ll = [line.strip() for line in f.read_text("utf8").splitlines()]
    st = []
    ar = 0
    obs = {}
    proj = None
    for line in ll:
        if m := re.match(r"区域 (\d) 一共", line):
            ar = int(m[1])
            if ar == 1:
                obs = {}
            obs[ar] = dict(area=ar, proj=proj or [], shelves=[], ev=[], wins=[], path=())
            obs[ar]["tiles"] = {}
            obs[ar]["edges"] = {}
            st.append(obs[ar])
        if line.startswith("估一下："):
            proj = ints(line)
        if not ar:
            continue
        o = obs[ar]
        if m := re.match(r"第 (\d) 列：(.*)", line):
            n = int(m[1])
            parts = m[2].split("｜")
            o["tiles"][n] = {g: h.strip() for g, h in re.findall(r"([上中下])=([^、　｜]+)", parts[0])}
            if len(parts) > 1:
                o["edges"][n] = {g: h.split("/") for g, h in re.findall(r"([上中下])→([上中下/]+)", parts[1])}
        if line.startswith("路线："):
            o["path"] = tuple(re.findall(r"\((..)\)", line))
        if line.startswith("事件「"):
            o["ev"].append(line.split("「")[1].split("」")[0])
        if line.startswith("…打赢了"):
            o["wins"].append(ints(line)[:2])
        if line.startswith("这一批货："):
            stars = []
            marks = 0
            for h in line.split("：")[1].split("；")[0].split("、"):
                n = int(h[-1]) if "×" in h else 1
                if "遗物" in h:
                    stars += [h.count("★")] * n
                if "随机" in h:
                    marks += n
            o["shelves"].append((stars, marks, *ints(line.split("手里 ")[1])[:2]))
        if line.startswith("这家商店："):

            def get(rx):
                return int(m[1].replace(",", "")) if (m := re.search(rx, line)) else 0

            o.update(
                r=get(r"遗物 (\d+)"),
                c=get(r"随机印记 (\d+)"),
                cost=get(r"花了 ([\d,]+)"),
                left=get(r"还剩 ([\d,]+)"),
                t=get(r"更新 (\d+)"),
            )
            o["bank"] = o["cost"] + o["left"]
            o["pts"] = o["c"] * 200 + o["r"] * 400
            if ar - 1 in obs and "left" in obs[ar - 1]:
                o["inc"] = o["bank"] - obs[ar - 1]["left"]
        if line.startswith("现在：角色"):
            o["final"] = ints(line)
            if ar == 5 and 4 in obs:
                o["carry"] = obs[4].get("left")

    return st


def paths(v):
    items = []

    def go(h, prev=()):
        n = len(prev) + 1
        opt = prev + (v["tiles"][n][h],)
        if n == max(v["tiles"]):
            items.append(opt)
            return
        for w in v["edges"].get(n, {}).get(h, []):
            if w in v["tiles"][n + 1]:
                go(w, opt)

    for h in v["tiles"].get(1, {}):
        go(h)
    return list(set(items))


def options(v):
    p = v["path"]
    return [
        t
        for t in paths(v)
        if sorted([s for s in t if s not in ("事件", "印记", "遗物")])
        == sorted([s for s in p if s not in ("事件", "印记", "遗物")])
        and t.count("遗物") == p.count("遗物")
    ]


def goods(ss):
    stars, marks = ss[:2]
    return [sp.Goods("relic", s, sp.price_of("relic", s, RATE), 400) for s in stars] + [
        sp.Goods("random", 0, 780, 200)
    ] * marks


def visit(a, coins, base, rule="old", stamp=False):
    og = coins
    area = a["area"]
    b = base
    if rule == "old":
        pl = sp.Planner(coins, RATE, area=area, trap=area == 4)
    if area == 3 and rule != "old":
        pl = sp.Planner(coins, RATE, area=3, F=third_future())
    for step in range(3):
        if len(a["shelves"]) <= step:
            if area == 4:
                gg = goods(a["shelves"][0])
            else:
                return None, coins, base
        else:
            gg = goods(a["shelves"][step])
        if area == 3 or rule == "old":
            ch = pl.decide(gg, coins, step, True)
        else:
            g, k = target(rule, WANT, AIM, b, 24 if area == 5 else 96)
            m = last_market(g) if area == 5 else fourth_market(g)
            ch = m.decide(gg, coins, k, step)
        c = sum(n * x.price for x, n in ch.plan)
        pts = sum(n * x.points for x, n in ch.plan)
        if stamp:
            print(step, coins, ch.why)
        b += pts
        coins -= c
        for x, n in ch.plan:
            for cnt in range(n):
                gg.remove(x)
        if area == 3 or rule == "old":
            ch = pl.decide(gg, coins, step, True)
        else:
            g, k = target(rule, WANT, AIM, b, 24 if area == 5 else 96)
            ch = (last_market(g) if area == 5 else fourth_market(g)).decide(gg, coins, k, step)
        if ch.act == "refresh":
            coins -= sp.REFRESH_COSTS[step]
        elif ch.act == "leave":
            break
        elif stamp:
            print("MORE", ch)
        assert coins >= 0 and ch.act != "buy", (area, base, step, og, b, coins, ch)
    return b - base, coins, b


def valid(st):
    for i, a in enumerate(st):
        if i < 4 or [v["area"] for v in st[i - 4 : i + 1]] != [1, 2, 3, 4, 5] or "final" not in a:
            continue
        one, two, x, y, z = st[i - 4 : i + 1]
        if not (
            all(v["path"] in paths(v) for v in (one, two, x, y, z))
            and all("bank" in v and v["shelves"] and 0 < v["bank"] <= 20000 for v in (x, y, z))
            and len(z["final"]) == 6
            and z["final"][2:4] == [6, 6]
            and z["proj"]
            and all(v["shelves"][0][2] == v["bank"] for v in (x, y, z))
        ):
            continue
        # 只接受真实咲恋价目表能重现的记录。防止新格式误解析。
        if z["final"][-1] != SC.score_if_cleared(*z["final"][:4]):
            continue
        if not all(visit(v, v["bank"], 0, "old")[:2] == (v["pts"], v["left"]) for v in (x, y, z)):
            continue
        yield two, x, y, z


def replay(x, y, z, rule):
    # 事件和战斗奖励保持原值。每一层只看当前及之前的货架。
    score5 = z["final"][-1] - z["pts"]
    score4 = z["proj"][0] - DELTA5 - y["pts"]
    p3, b3, _ = visit(x, x["bank"], 0, rule)
    if p3 is None:
        return None
    p4, b4, _ = visit(y, b3 + y["inc"], score4 + p3 - x["pts"], rule)
    if p4 is None:
        return None
    p5, _, final = visit(z, b4 + z["inc"], score5 + p3 - x["pts"] + p4 - y["pts"], rule)
    return final if p5 is not None else None


@lru_cache(None)
def best_shop(area, include_choose=False):
    shelves = sp.refresh_shelves(area == 4, area, RATE)
    cheapest = min((v for _, v in shelves), key=lambda goods: sum(g.price for g in goods))
    if include_choose and area in (4, 5):
        cheapest = cheapest + [sp.Goods("choose", 0, 1820, 200)]
    front = list(_front(cheapest))
    prices = {0: 0}
    for n in range(1, 4):
        for items in itertools.product(front, repeat=n):
            k = sum(row[0] for row in items)
            cash = sum(row[1] for row in items) + sum(sp.REFRESH_COSTS[: n - 1])
            prices[k] = min(cash, prices.get(k, 10**8))
    return prices


def theoretical(x, y, z, extra=0, include_choose=False):
    available = {0: x["bank"] + extra}
    for area, income in [(3, 0), (4, y["inc"]), (5, z["inc"])]:
        nxt = {}
        for k, cash in available.items():
            for buy, cost in best_shop(area, include_choose).items():
                spare = cash + income - cost
                if spare >= 0:
                    nxt[k + buy] = max(nxt.get(k + buy, 0), spare)
        available = nxt
    return z["final"][-1] - z["pts"] - x["pts"] - y["pts"] + 200 * max(available)


def best_case(cases):
    # 给第三、五店每一屏都发最低价遗物，四店保持现在的固定货架。
    # 不改路线、胜负、战斗时间、事件和所有店外收获。
    tops = [theoretical(x, y, z) for _, x, y, z in cases]
    return dict(
        same_route_and_income=sorted(tops),
        best=max(tops),
        best_with_choice=max(theoretical(x, y, z, include_choose=True) for _, x, y, z in cases),
        possible_53000=sum(score >= AIM for score in tops),
        best_if_extra_1800=max(theoretical(x, y, z, 1800) for _, x, y, z in cases),
    )


def trace(st, cases):
    counts = {}
    for area in (2, 3):
        subset = [v for v in st if v["area"] == area and v["path"] and v["path"] in paths(v)]
        counts[area] = dict(layouts=len(subset), more=sum(extra(v) > 0 for v in subset))
    shelves = {
        a: Counter(s for v in st if v["area"] == a for shelf in v["shelves"] for s in shelf[0])
        for a in [3, 4, 5]
    }
    replayed = {}
    for rule in ("old", "steady", "record"):
        vals = [(replay(x, y, z, rule), z["final"][-1]) for _, x, y, z in cases]
        seen = [(p, q) for p, q in vals if p is not None]
        replayed[rule] = dict(
            missing=len(vals) - len(seen),
            delta=dict(Counter(p - q for p, q in seen)),
            mean_delta=round(mean(p - q for p, q in seen), 1) if seen else None,
            lost_passes=sum(p < WANT <= q for p, q in seen),
            extra_passes=sum(q < WANT <= p for p, q in seen),
        )
    return dict(routes=counts, stars=shelves, valid=len(cases), paired=replayed, optimistic=best_case(cases))


def extra(v):
    return max(0, max([t.count("事件") for t in options(v)] or [0]) - v["path"].count("事件"))


def visit_many(area, bank, base, draws, rule):
    # 并列时与实装相同，先拿眼前分，再选便宜的。按批决策，不允许提前看刷出的商品。
    shelves = sp.refresh_shelves(area == 4, area, RATE)
    fronts = [list(_front(batch)) for _, batch in shelves]
    legacy = rule == "old" or area == 3
    if legacy:
        planner = sp.Planner(
            MAX_CASH, RATE, area=area, trap=area == 4, F=third_future() if rule != "old" else None
        )
    else:
        goals = Goals(10, 1200, 3200) if rule == "record" else Goals(0, 1200, 0)
        market = (last_market if area == 5 else fourth_market)(goals)
        high = AIM if rule == "record" else WANT
    paid = np.zeros_like(bank)
    renew = np.zeros_like(bank)
    cash = bank.copy()
    active = np.ones(len(cash), dtype=bool)
    for r in range(3):
        if not active.any():
            break
        go_next = np.zeros_like(active)
        for shelf, front in enumerate(fronts):
            select = np.flatnonzero(active & (draws[r] == shelf))
            if not len(select):
                continue
            c = cash[select]
            if not legacy:
                k = np.maximum(0, (high - base[select] - paid[select]) // UNIT)
                after = market.continue_at[r]
                if c.max() // 10 >= len(after.sure):
                    raise AssertionError("超出计算范围")
                guard = 0
                if area == 5:
                    floor = np.maximum.reduce(
                        [
                            np.where(c >= price, u + after.sure[np.maximum(0, (c - price) // 10)], -1)
                            for u, price, _ in front
                        ]
                    )
                    guard = _protect(goals, k, floor)
            score = np.full(c.size, -np.inf)
            pu = np.zeros_like(c)
            pc = np.zeros_like(c)
            for u, cost, _ in front:
                left = np.maximum(0, (c - cost) // 10)
                if legacy:
                    feasible = c >= cost
                    value = u * UNIT + planner.H[r][left]
                else:
                    feasible = (c >= cost) & (u + after.sure[left] >= guard)
                    ix = np.clip(k - u, 0, after.expected.shape[1] - 1)
                    value = u * UNIT + goals.utility(after.expected[:, ix, left])
                changed = feasible & (value > score + 1e-6)
                score[changed] = value[changed]
                pu[changed] = u
                pc[changed] = cost
            paid[select] += pu * UNIT
            cash[select] -= pc
            if r < 2:
                left = (c - pc) // 10
                if legacy:
                    again = planner.H[r][left] > planner.F[left] + 1e-6
                else:
                    ix = np.clip(k - pu, 0, after.expected.shape[1] - 1)
                    again = (
                        goals.utility(after.expected[:, ix, left])
                        > goals.utility(market.leave.expected[:, ix, left]) + 1e-6
                    )
                go_next[select] = again
        active = go_next
        if r < 2:
            cash[active] -= sp.REFRESH_COSTS[r]
            renew[active] += 1
        assert cash.min() >= 0
    return paid, cash, renew


def sample_events(rng, count, arena_rate, area):
    # 替换一格原本值 600 分的印记。非斗技场情形参考这批日志的事件种类，近似档位。
    # 二层公会办、迷路、石板；三层迷路、纯、箱子、石板、猜拳。各层奖励不能跨用。
    size = len(count)
    added = np.zeros(size, dtype=int)
    money = np.zeros(size, dtype=int)
    battles = np.zeros(size, dtype=int)
    if area == 2:
        others = [(10, 400, 200), (2, 400, 0), (1.5, 0, 1500), (1.5, 0, 2000)]
    else:
        others = [
            (5, 400, 0),
            (2, 600, 0),
            (2, 800, 0),
            (2, 1000, 0),
            (7, 0, 2000),
            (5, 0, 1500),
            (5, 0, 2000),
            (4.5, 0, 3000),
            (4.5, 0, 1000),
        ]
    w, sc, coin = map(np.asarray, zip(*others))
    for k in range(2):
        pick = rng.choice(len(w), size, p=w / w.sum())
        is_arena = rng.random(size) < arena_rate
        take = count > k
        added += np.where(take & ~is_arena, sc[pick] - 600, 0).astype(int)
        money += np.where(take, np.where(is_arena, 1900, coin[pick]), 0).astype(int)
        battles += take & is_arena
    return added, money, battles


def summary(arr, orig):
    d = arr - orig
    return dict(
        mean=round(float(np.mean(arr)), 2),
        delta=round(float(np.mean(d)), 2),
        unlocks=int(((arr >= WANT) & (orig < WANT)).sum()),
        lost=int(((orig >= WANT) & (arr < WANT)).sum()),
        pass_rate={n: round(float((arr >= n).mean()), 6) for n in (51000, 51600, 52000, 52600, 53000)},
        n53000=int((arr >= AIM).sum()),
        fraction_better=round(float((d > 0).mean()), 4),
        fraction_worse=round(float((d < 0).mean()), 4),
    )


def simulate(cases, repeat, seed=160318, arena_rate=0.2, stars=(0.55, 0.33, 0.12)):
    rng = np.random.default_rng(seed)
    count = len(cases) * repeat

    def col(fn):
        return np.repeat([fn(*v) for v in cases], repeat)

    bank3 = col(lambda _, x, y, z: x["bank"])
    inc4 = col(lambda _, x, y, z: y["inc"])
    inc5 = col(lambda _, x, y, z: z["inc"])
    base4 = col(lambda _, x, y, z: z["proj"][0] - DELTA5 - y["pts"] - x["pts"])
    base5 = col(lambda _, x, y, z: z["final"][-1] - z["pts"] - y["pts"] - x["pts"])
    a2 = col(lambda a, x, y, z: extra(a))
    a3 = col(lambda a, x, y, z: extra(x))
    weights = Counter()
    for t in product(range(3), repeat=3):
        weights[tuple(sorted(t))] += stars[t[0]] * stars[t[1]] * stars[t[2]]
    probs = [
        weights[tuple(sorted(g.stars - 1 for g in batch if g.kind == "relic"))]
        for _, batch in sp.refresh_shelves(False, 5, RATE)
    ]
    d3 = rng.choice(len(probs), (3, count), p=probs)
    d4 = np.zeros_like(d3)
    d5 = rng.choice(len(probs), (3, count), p=probs)
    r2, r3 = arena_rate if isinstance(arena_rate, tuple) else (arena_rate, arena_rate)
    ev2, m2, b2 = sample_events(rng, a2, r2, 2)
    ev3, m3, b3 = sample_events(rng, a3, r3, 3)
    info = dict(
        n=count,
        layouts=len(cases),
        seed=seed,
        stars=stars,
        arena=arena_rate,
        additional_events=round(float(np.mean(a2 + a3)), 2),
        additional_battles=round(float(np.mean(b2 + b3)), 2),
    )
    ref = None
    for label, rule, points, coins, seconds in [
        ("old", "old", 0, 0, 0),
        ("steady", "steady", 0, 0, 0),
        ("peak_shops", "record", 0, 0, 0),
        ("peak_route", "record", ev2 + ev3, m2 + m3, 0),
        ("only_area2", "record", ev2, m2, 0),
        ("only_area3", "record", ev3, m3, 0),
        ("faster_10s", "steady", 0, 0, 10),
        ("faster_30s", "steady", 0, 0, 30),
        ("faster_60s", "steady", 0, 0, 60),
    ]:
        # 均匀分配在各店之前的战斗。仅为节时灵敏度分析，不计现实动画时间。
        gain = seconds * 15
        p3, c3, r3 = visit_many(3, bank3 + coins + gain * 5 // 10, base4, d3, rule)
        p4, c4, r4 = visit_many(4, c3 + inc4 + gain * 3 // 10, base4 + points + p3, d4, rule)
        sub = base5 + points + p3 + p4
        p5, c5, r5 = visit_many(5, c4 + inc5 + gain * 2 // 10, sub, d5, rule)
        scores = sub + p5
        if ref is None:
            ref = scores
        info[label] = summary(scores, ref)
        info[label]["refreshes"] = round(float(np.mean(r3 + r4 + r5)), 3)
        info[label]["cash_left"] = round(float(np.mean(c5)), 1)
    return info


def record_example(rule, extra_price=None):
    """将 12 月 11 日纪录的三段净收入固定，构造理想货架，逐件重算。没有原始货架。"""
    cash = points = 0
    details = []
    for area, income, start in ((3, 10210, 0), (4, 10350, 38400), (5, 6060, 45000)):
        cash += income
        initial = cash
        legacy = rule == "old" or area == 3
        if legacy:
            planner = sp.Planner(
                cash, RATE, area=area, trap=area == 4, F=third_future() if rule != "old" else None
            )
        bought = Counter()
        shelves = sorted(
            (goods for _, goods in sp.refresh_shelves(area == 4, area, RATE)),
            key=lambda goods: sum(g.price for g in goods),
        )
        for r in range(3):
            goods = list(shelves[1 if extra_price == (area, r) else 0])
            while True:
                if legacy:
                    ch = planner.decide(goods, cash, r, True)
                else:
                    goals, k = target(rule, WANT, AIM, start + points, 24 if area == 5 else 96)
                    market = last_market(goals) if area == 5 else fourth_market(goals)
                    ch = market.decide(goods, cash, k, r, True)
                if ch.act == "buy":
                    goods.remove(ch.goods)
                    bought[ch.goods.kind] += 1
                    cash -= ch.goods.price
                    points += ch.goods.points
                elif ch.act == "refresh":
                    cash -= sp.REFRESH_COSTS[r]
                    break
                else:
                    assert ch.act == "leave"
                    break
            assert cash >= 0
            if ch.act == "leave":
                break
        details.append(dict(area=area, enter=initial, left=cash, refreshes=r, **bought))
    return dict(score=45000 + points, left=cash, stores=details)


def record_analysis():
    """展示极端上限和货架敏感性，和可核对的实际回放分开。"""
    return dict(
        assumptions="仅示例。固定净收入，三店和末店遗物均为最低价，四店固定。",
        historical_final=52600,
        income=[10210, 10350, 6060],
        non_shop_points=45000,
        old=record_example("old"),
        steady=record_example("steady"),
        record=record_example("record"),
        downgraded=[
            dict(area=a, page=i + 1, score=record_example("record", (a, i))["score"])
            for a, n in ((3, 2), (5, 3))
            for i in range(n)
        ],
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--since", default="", help="只读该时间起的迷宫输出文件")
    ap.add_argument("--until", default="20261229")
    ap.add_argument("--repeat", type=int, default=1000)
    ap.add_argument("--sensitivity", action="store_true")
    ap.add_argument("--out", default="score-replay.json")
    a = ap.parse_args()
    if not 1 <= a.repeat <= 20000:
        ap.error("重复次数限 1～20000")
    files = sorted(p for p in (ROOT / "src/logs/输出").glob("*maze.txt") if a.since <= p.name < a.until)
    traces = [read_log(f) for f in files]
    cases = [x for st in traces for x in valid(st)]
    if not cases:
        raise SystemExit("没有匹配的完整历史商店记录")
    if len(cases) * a.repeat > 500000:
        raise SystemExit("样本过多，请缩小时间范围或减少重复数")
    dest = ROOT / ".build/bench"
    dest.mkdir(exist_ok=True, parents=True)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.json", a.out):
        ap.error("输出需为 JSON 文件名")
    path = dest / a.out
    agg = trace([x for st in traces for x in st], cases)
    print(json.dumps(agg, ensure_ascii=False), flush=True)
    doc = dict(since=a.since, until=a.until, history=agg, record_example=record_analysis(), model=[])
    scenarios = [(0.20, (0.55, 0.33, 0.12))]
    if a.sensitivity:
        scenarios += [
            (0.10, (0.55, 0.33, 0.12)),
            (0.30, (0.55, 0.33, 0.12)),
            (0.2, (0.59, 0.35, 0.06)),
            (0.2, (0.44, 0.36, 0.20)),
            ((6 / 21, 6 / 43), (0.59, 0.35, 0.06)),
        ]
    for rate, stars in scenarios:
        run = simulate(cases, a.repeat, arena_rate=rate, stars=stars)
        doc["model"].append(run)
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), "utf8")
        print(
            rate,
            stars,
            [
                (k, run[k]["mean"], run[k]["pass_rate"][51000], run[k]["n53000"])
                for k in ("old", "steady", "peak_route")
            ],
            flush=True,
        )
    print(path)


if __name__ == "__main__":
    main()
