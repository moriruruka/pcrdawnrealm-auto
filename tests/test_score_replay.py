"""快速重放必须和程序逐次确认购买、扣款、再决定是否刷新一致。"""

from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze import scoreplan as plan, shopplan as sp
import score_replay as replay


def play_one(area, bank, base, pages, rule):
    points = 0
    if area == 3 or rule == "old":
        pl = sp.Planner(
            bank, plan.RATE, area=area, trap=area == 4, F=plan.third_future() if rule != "old" else None
        )
    for r, shelf in enumerate(pages):
        remaining = shelf.copy()
        while True:
            if area == 3 or rule == "old":
                ch = pl.decide(remaining, bank, r)
            else:
                goal, k = plan.target(rule, 51000, 53000, base + points, 24 if area == 5 else 96)
                engine = plan.last_market(goal) if area == 5 else plan.fourth_market(goal)
                ch = engine.decide(remaining, bank, k, r)
            if ch.act == "leave":
                return points, bank, r
            if ch.act == "refresh":
                bank -= sp.REFRESH_COSTS[r]
                break
            if ch.act != "buy" or ch.goods is None:
                raise AssertionError(ch)
            remaining.remove(ch.goods)
            points += ch.goods.points
            bank -= ch.goods.price
            if bank < 0:
                raise AssertionError("超支")
    raise AssertionError("超过刷新上限")


class Replay(unittest.TestCase):
    def test_vector_against_actual_actions(self):
        rng = np.random.default_rng(44444)
        n = 24
        for area in (3, 4, 5):
            shelves = sp.refresh_shelves(area == 4, area, plan.RATE)
            bank = rng.integers(1100, 21800, n)
            bases = rng.integers(195 if area == 4 else 222, 225 if area == 4 else 266, n) * 200
            draws = rng.integers(0, len(shelves), (3, n))
            for policy in ("old", "steady") if area == 3 else ("old", "steady", "record"):
                paid, cash, refresh = replay.visit_many(area, bank, bases, draws, policy)
                for i in range(n):
                    pages = [shelves[j][1] for j in draws[:, i]]
                    result = play_one(area, int(bank[i]), int(bases[i]), pages, policy)
                    self.assertEqual(result, (paid[i], cash[i], refresh[i]), (area, policy, i))

    def test_record_scenario_at_each_purchase(self):
        from longniang_pcr.maze import shop
        from longniang_pcr.maze.options import RunOptions
        from longniang_pcr.maze.state import RunState, Hud

        details = replay.record_analysis()
        self.assertEqual(details["old"]["score"], 52800)
        self.assertEqual(details["record"]["score"], 53000)
        self.assertTrue(all(q["score"] == 52800 for q in details["downgraded"]))
        path = "normal mark normal mark relic mark normal relic extreme event relic normal event mark extreme shop boss mark extreme event normal extreme mark shop normal event extreme relic extreme shop boss".split()
        for rule in ("steady", "record"):
            opts = RunOptions(score_mode=rule, settle=51000, peak_score=53000)
            cash = joined = relics = 0
            for area, n, add, chars, rs in (
                (3, 16, 10210, 28, 7),
                (4, 24, 10350, 37, 12),
                (5, 30, 6060, 41, 16),
            ):
                cash += add
                s = RunState(
                    area=area,
                    guild="咲恋救济院",
                    moves=path[:n],
                    hud=Hud(chars=chars + joined, relics=rs + relics, coins=cash),
                )
                v = shop.Visit()
                page = min(
                    (g for _, g in sp.refresh_shelves(area == 4, area, plan.RATE)),
                    key=lambda items: sum(g.price for g in items),
                )
                for r in range(3):
                    cells = [[g.kind, g.stars, None, None, g.price, "buy"] for g in page]
                    if area != 3:
                        cells.append(["choose", 0, None, None, 1820, "buy"])
                    v.catalog = [cells]
                    v.batch_bought = []
                    v.refreshes = r
                    for _ in range(len(cells) + 1):
                        rest = shop._remaining(v)
                        action = plan.shop_choice(
                            s, opts, {}, v, rest, sp.goods_of(rest), cash, r < 2, plan.RATE
                        )
                        self.assertIsNotNone(action)
                        if action.act == "leave":
                            break
                        if action.act == "refresh":
                            cash -= sp.REFRESH_COSTS[r]
                            break
                        g = action.goods
                        cash -= g.price
                        v.bought.append([g.kind, g.stars, None, None, g.price])
                        v.batch_bought.append((g.kind, g.stars, g.price))
                        joined += g.kind == "random"
                        relics += g.kind == "relic"
                    if action.act == "leave":
                        break
                expected = details[rule]["stores"][area - 3]
                self.assertEqual(cash, expected["left"])
                self.assertEqual(r, expected["refreshes"])
            self.assertEqual((45000 + 200 * joined + 400 * relics, cash), (53000, 70))

    def test_last_store_price_curve(self):
        cost = replay.best_shop(5, include_choose=True)
        for i, minimum in enumerate(plan.optimistic_costs()):
            self.assertEqual(min(v for k, v in cost.items() if k >= i), minimum)


if __name__ == "__main__":
    unittest.main()
