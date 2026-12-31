"""咲恋难度五。包括保线反例、最低价上限、撤退复核以及策略选择。"""

from itertools import product
from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze import map as world, scoreplan as plan, shopplan as sp, shop
from longniang_pcr.maze.score import score_if_cleared
from longniang_pcr.maze.state import RunState, Hud
from longniang_pcr.maze.route import AreaMap, Route
from longniang_pcr.maze.options import RunOptions

# 12 月 28 日的一条地图路线。斗技场的额外战斗不改变 moves。
PATH = "normal mark normal mark relic mark normal relic extreme event relic normal event mark extreme shop boss mark extreme event normal extreme mark shop normal event extreme relic extreme shop boss".split()


def ctx_at(col=2, chars=47, relics=16, coins=10505):
    s = RunState(
        area=5,
        col=col,
        guild="咲恋救济院",
        area_moves=PATH[24 : 24 + col],
        moves=PATH[: 24 + col],
        roster=list(range(chars)),
        relics=list(range(relics)),
        hud=Hud(chars=chars, relics=relics, coins=coins),
    )
    s.route = Route([], kinds=PATH[24 + col :])
    layout = s.area_map = AreaMap(area=5, complete=True)
    for i, k in enumerate(PATH[24:], 1):
        layout.set_tile(i, 416, k, True)
        if i in (4, 6):
            layout.set_tile(i, 240, None, False)
            layout.set_tile(i, 592, None, False)
        if i in (3, 5):
            layout.set_tile(i, 240, "normal", True)
    opts = RunOptions(score_mode="steady", spend=True, settle=51000, abort_early="on", shop2=True)
    return Obj(
        opts=opts,
        state=s,
        r=Mock(),
        log=Mock(),
        cfg={"maze": {"difficulty": 5}},
        services={"score_prices": {3, 4}, "score_refresh": {(0, 300), (1, 600)}, "shop_factor": plan.RATE},
    )


def observed(ctx):
    h = ctx.state.hud
    ctx.services["score_observed"] = (h.chars, h.relics, h.coins)
    return world._late_check(ctx)


class ImplicitArena(unittest.TestCase):
    def test_arena_battle_never_counts_as_extreme_map_tile(self):
        from longniang_pcr.maze import event
        from longniang_pcr.maze.state import Fight

        ctx = ctx_at(col=1)
        s = ctx.state
        s.tmp.pending_ly = 416
        ctx.eyes = Mock()
        ctx.eyes.choose_buttons.return_value = ["left", "right"]
        ctx.eyes.event.return_value = "arena"
        ctx.services["event_defaults"] = {"arena": 2}
        with patch.object(event, "tap_wait"):
            event.on_event(ctx, Mock())
        self.assertTrue(s.tmp.pending_event)
        s.fight = Fight(kind="extreme", result=True)
        world._implicit_step(ctx)
        self.assertEqual(s.moves[-1], "event")
        self.assertEqual(s.moves.count("extreme"), 4)
        self.assertFalse(s.tmp.pending_event)
        s.tmp.pending_ly = 416
        s.tmp.pending_fight = s.fight
        s.fight = Fight(kind="extreme", result=True)
        world._implicit_step(ctx)
        self.assertEqual(s.moves.count("extreme"), 5)

    def test_manual_confirmation_and_previous_battle_do_not_inflate_score(self):
        from longniang_pcr.maze.state import Fight

        for source in ("move", "map"):
            ctx = ctx_at(col=1)
            s = ctx.state
            s.tmp.pending_ly = 416
            s.fight = Fight(kind="extreme", result=True)
            if source == "move":
                s.tmp.pending_move = "event"
            else:
                s.tmp.pending_fight = s.fight
            world._implicit_step(ctx)
            self.assertEqual(s.moves[-1], "event")
            self.assertEqual(s.moves.count("extreme"), 4)


class Forecast(unittest.TestCase):
    def test_real_snapshot_progression(self):
        for col, c, r, money in [
            (2, 47, 16, 10505),
            (3, 48, 17, 12005),
            (4, 48, 18, 12005),
            (5, 49, 19, 13475),
        ]:
            ctx = ctx_at(col, c, r, money)
            s = ctx.state
            f = plan.on_route(s, s.route, 51000)
            self.assertEqual(f.base, 47800)
            self.assertEqual(f.fights, (2, 1, 1, 0)[col - 2])
            self.assertGreaterEqual(f.upper, 51200)
            self.assertFalse(observed(ctx))
        self.assertEqual(score_if_cleared(54, 25, 6, 6), 51200)
        self.assertEqual(score_if_cleared(51, 30, 6, 6), 52600)

    def test_optimistic_matches_exhaustive_shelves(self):
        costs = {}
        single = [
            (r * 1170 + m * 780 + c * 1820, r * 400 + (m + c) * 200)
            for r in range(4)
            for m in range(3)
            for c in range(2)
        ]
        for pages in range(1, 4):
            for pack in product(single, repeat=pages):
                cash = sum(x[0] for x in pack) + sum((300, 600)[: pages - 1])
                costs[cash] = max(costs.get(cash, 0), sum(x[1] for x in pack))
        for bound in sorted(costs):
            for coins in (bound - 1, bound, bound + 1):
                self.assertEqual(
                    plan.optimistic(coins), max((v for c, v in costs.items() if c <= coins), default=0)
                )
        self.assertEqual(plan.optimistic(999999), 5400)

    def test_low_probability_or_equal_upper_is_not_a_stop(self):
        ctx = ctx_at(chars=47, relics=16, coins=7645)
        f = plan.on_route(ctx.state, ctx.state.route, 51000)
        self.assertLess(f.probability, 0.06)
        self.assertGreaterEqual(f.upper, 51000)
        for line in (51000, f.upper):
            ctx.opts.settle = line
            self.assertFalse(observed(ctx))
            self.assertFalse(ctx.state.retreat)
        ctx.opts.score_mode = "record"
        self.assertFalse(observed(ctx))
        self.assertEqual(ctx.opts.peak_score, 53000)

    def test_two_fresh_observations_and_same_balance_required(self):
        ctx = ctx_at(coins=1000)
        self.assertTrue(observed(ctx))
        self.assertFalse(ctx.state.retreat)
        self.assertFalse(world._late_check(ctx))
        self.assertTrue(observed(ctx))
        ctx.state.hud.coins += 5
        self.assertTrue(observed(ctx))
        self.assertFalse(ctx.state.retreat)
        self.assertTrue(observed(ctx))
        self.assertTrue(ctx.state.retreat and ctx.state.restart and ctx.state.aborted)

    def test_unsafe_or_disabled_pass_through(self):
        for key, v in [
            ("opts.spend", False),
            ("opts.abort_early", "observe"),
            ("opts.abort_early", "off"),
            ("opts.settle", 0),
            ("opts.score_mode", "original"),
            ("state.synced", False),
            ("state.took_over", True),
            ("state.history_unseen", True),
            ("state.guild", "其他"),
            ("state.area_map.complete", False),
            ("state.route.unsure", True),
            ("state.route.dead_end", True),
            ("state.hud.coins", None),
            ("state.unknown_joins", 1),
            ("state.col", 1),
        ]:
            ctx = ctx_at(coins=1000)
            obj = ctx
            for node in key.split(".")[:-1]:
                obj = getattr(obj, node)
            setattr(obj, key.split(".")[-1], v)
            self.assertFalse(observed(ctx), key)
            self.assertFalse(observed(ctx), key)
            self.assertFalse(ctx.state.retreat)
        for case in ("price", "factor", "visible", "edge", "unread", "config", "next", "changed", "refresh"):
            ctx = ctx_at(coins=1000)
            s = ctx.state
            if case == "refresh":
                ctx.services["score_refresh"] = {(0, 300)}
            if case == "changed":
                ctx.services["changed_shop"] = True
            if case == "price":
                ctx.services["score_prices"] = {3}
            if case == "factor":
                ctx.services["shop_factor"] = None
            if case == "visible":
                s.area_map.set_tile(4, 240, None, True)
            if case == "edge":
                s.area_map.add_edges(5, {(416, 240): 1.0})
            if case == "unread":
                s.moves[1] = "unknown"
            if case == "config":
                ctx.cfg["maze"]["abort_area_max"] = 4
            if case == "next":
                s.route.kinds[2] = "normal"
            self.assertFalse(observed(ctx), case)
            self.assertFalse(ctx.state.retreat)

    def test_refresh_dialog_price_checked_before_confirming(self):
        ctx = ctx_at()
        ctx.services.pop("score_refresh")
        ctx.cfg["maze"]["shop"] = {"refresh_max": 600}
        ctx.eyes, ctx.keep_going = Mock(), Mock()
        v = ctx.services["shop"] = shop.Visit(refresh_wait=True, expected_refresh=300)
        ctx.eyes.refresh_dialog.return_value = dict(alpha=True, cost=300, have=4600)
        shop.on_refresh(ctx, Mock())
        self.assertEqual(ctx.services["score_refresh"], {(0, 300)})
        self.assertEqual(v.refreshes, 1)
        self.assertEqual(v.spent, 300)
        ctx.r.tap.reset_mock()
        v.expected_refresh, v.refresh_wait = 600, True
        ctx.eyes.refresh_dialog.return_value = dict(alpha=True, cost=500, have=4300)
        with patch.object(shop, "tap_key") as tap:
            for _ in range(5):
                shop.on_refresh(ctx, Mock())
            self.assertEqual(tap.call_args.args[2], "refresh.cancel")
        self.assertTrue(ctx.services["changed_shop"])
        ctx.r.tap.assert_not_called()
        self.assertEqual(v.spent, 300)

    def test_events_only_in_record_policy(self):
        ctx = ctx_at()
        s = ctx.state
        s.area = 2
        s.area_map = m = AreaMap(area=2, complete=True)
        m.set_tile(1, 240, "mark", True)
        m.set_tile(1, 592, "event", True)
        m.set_tile(2, 416, "extreme", True)
        m.add_edges(1, {(240, 416): 1.0, (592, 416): 1.0})

        def picked():
            return world._plan(ctx, 1, [240, 592]).kinds

        self.assertEqual(picked(), ["mark", "extreme"])
        ctx.opts.score_mode = "record"
        self.assertEqual(picked(), ["event", "extreme"])
        ctx.opts.peak_score = ctx.opts.settle
        self.assertEqual(picked(), ["mark", "extreme"])
        ctx.opts.peak_score = 53000
        ctx.cfg["maze"]["route_values"] = {"mark": 601}
        self.assertEqual(picked(), ["mark", "extreme"])
        self.assertFalse(plan.event_swap(Route([], kinds=["relic"]), Route([], kinds=["event"])))
        self.assertFalse(
            plan.event_swap(Route([], kinds=["extreme", "mark"]), Route([], kinds=["normal", "event"]))
        )
        self.assertFalse(plan.event_swap(Route([], kinds=["mark"]), Route([], kinds=["event"], unsure=True)))


class Shop(unittest.TestCase):
    def test_neutral_expected_value_same_as_existing_dp(self):
        expected = sp.Planner(plan.MAX_CASH, plan.RATE, area=5).fresh_value()
        actual = plan.last_market(plan.Goals(0, 0, 0)).tables[0].expected[0, 0]
        np.testing.assert_allclose(actual, expected[: len(actual)], atol=1e-7)

    def test_target_ceil_and_peak_independent(self):
        goals, k = plan.target("record", 51001, 53003, 50000, 24)
        self.assertEqual((goals.gap, k), (10, 16))
        for mode in ("original", "steady"):
            self.assertEqual(plan.target(mode, 51000, 53000, 50000, 24)[1], 5)
        self.assertEqual(plan.target("record", 51000, 53000, 49200, 24)[1], 19)
        self.assertEqual(plan.target("record", 51000, 53000, 53000, 24)[1], 0)
        self.assertEqual(plan.target("record", 51000, 53000, 42000, 24)[1], 0)
        self.assertEqual(plan.target("record", 51000, 53000, 51000, 24)[1], 10)

    def test_pass_preserved_over_every_next_shelf(self):
        # 49,000 分、8,200 金币。眼前可见三件一星，后面两页即使全是三星也够过线。
        shelves = [batch for p, batch in sp.refresh_shelves(False, 5, plan.RATE)]

        def run(base, cash, seq):
            for page, stock in enumerate(seq):
                items = list(stock)
                for _ in range(len(items) + 1):
                    goal, k = plan.target("record", 51000, 53000, base, 24)
                    ch = plan.last_market(goal).decide(items, cash, k, page)
                    if ch.act == "buy":
                        items.remove(ch.goods)
                        self.assertLessEqual(ch.goods.price, cash)
                        cash -= ch.goods.price
                        base += ch.goods.points
                    elif ch.act == "leave":
                        return base
                    elif ch.act == "refresh":
                        self.assertLess(page, 2)
                        cash -= sp.REFRESH_COSTS[page]
                        self.assertGreaterEqual(cash, 0)
                        break
                    else:
                        self.fail(ch.act)
            self.fail("未终止")

        for a, b in product(shelves, repeat=2):
            self.assertGreaterEqual(run(49000, 8200, (shelves[0], a, b)), 51000)
            self.assertGreaterEqual(run(51000, 8200, (shelves[0], a, b)), 53000)

    def test_no_refresh_never_plans_more_than_available(self):
        m = plan.last_market(plan.Goals(10, 1200, 3200))
        for p, goods in sp.refresh_shelves(False, 5, plan.RATE):
            for cash in (0, 779, 780, 1170, 1720, 2900, 7500, 22000):
                ch = m.decide(goods, cash, 12, 0, False)
                self.assertNotEqual(ch.act, "refresh")
                best = max(v for c, v, which in sp._combos(goods) if c <= cash)
                self.assertEqual(sum(g.points * n for g, n in ch.plan), best)

    def test_real_price_and_missing_fields_fall_back(self):
        ctx = ctx_at(6, 49, 19, 13475)
        s = ctx.state
        v = shop.Visit()
        items = (
            [["relic", 1, None, None, 1170, "buy"] for _ in range(3)]
            + [["random", 0, None, None, 780, "buy"] for _ in range(2)]
            + [["choose", 0, None, None, 1820, "buy"]]
        )
        self.assertFalse(plan.typical(items[:-1], 5))

        def pick(factor=plan.RATE):
            return plan.shop_choice(
                s, ctx.opts, ctx.cfg["maze"], v, items, sp.goods_of(items), s.hud.coins, False, factor
            )

        self.assertEqual(pick().act, "buy")
        self.assertIsNone(pick(None))
        self.assertIsNone(pick(1))
        items[0][-2] = 1350
        self.assertIsNone(pick())
        items[0][-2] = 1170
        s.hud.chars = None
        self.assertIsNone(pick())
        s.hud.chars = 49
        v.bought = [["relic", 1, None, None, 1170], ["random", 0, None, None, 780]]
        self.assertEqual(pick().act, "buy")
        v.bought.append(["choose", 0, None, None, 1820])
        self.assertIsNone(pick())
        v.bought.clear()
        ctx.opts.score_mode = "original"
        self.assertIsNone(pick())


if __name__ == "__main__":
    unittest.main()
