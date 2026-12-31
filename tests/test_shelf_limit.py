"""第五层最后一家店的上界、证据和关闭顺序。仅用假画面和历史数字。"""
from copy import deepcopy
from itertools import product
from types import SimpleNamespace as Obj
from unittest import TestCase, main
from unittest.mock import Mock, patch

from test_score_shop import ctx_at, observed, plan, shop, sp, world
from longniang_pcr.ops.vision.shop import Item, ShopView


def shelf(stars=(1, 3, 1), coins=12490, refresh=True):
    items = [Item(0, i, "relic", s, "guard", None, sp.price_of("relic", s, plan.RATE), "buy")
             for i, s in enumerate(stars)]
    items += [Item(1, i, k, 0, None, "support", sp.price_of(k, None, plan.RATE), "buy")
              for i, k in enumerate(("choose", "random", "random"))]
    return ShopView(items, [260, 514], coins, refresh)


def entry(chars=48, relics=18, coins=12490):
    ctx = ctx_at(5, chars, relics, coins)
    ctx.r.step_mode = False
    ctx.cfg["maze"]["shop"] = {"buy": True, "refresh_max": 600}
    ctx.judge = Obj(sim=Obj(verified_maze_version="current", ready=True, status=Obj(cn_version="current")))
    ctx.r.look.return_value = Obj(page="map", img=object())
    ctx.eyes = Mock()
    ctx.eyes.hud.return_value = dict(chars=chars, relics=relics, coins=coins)
    ctx.keep_going = Mock()
    return ctx


def in_shop():
    ctx = entry()
    assert not observed(ctx)
    assert ctx.services["score_shop_entry"].base == 47200
    ctx.state.step_on("shop", 416)
    ctx.r.look.return_value = Obj(page="dlg_shop", img=object())
    ctx.services["shop"] = shop.Visit(need_top=False, coins=12490)
    return ctx


def check(ctx, v, view, again=None):
    return shop._shelf_limit(ctx, ctx.r.look.return_value, v, [it.as_list() for it in view.items], view,
                             deepcopy(view) if again is None else again)


class Optimistic(TestCase):
    def test_independent_knapsack(self):
        # 对每件实物分别做 0/1 背包，包含选择印记，核对每个达标档位所需的最少金币。
        for known in ((), ((1, 3, 1),), ((2, 3, 3), (2, 1, 3)), ((3, 3, 1), (3, 3, 3), (2, 1, 2))):
            cash = [10**9] * 28
            for count in range(max(1, len(known)), 4):
                goods = list(known) + [(1, 1, 1)] * (count - len(known))
                dp = {0: (0, 300, 900)[count - 1]}
                for page in goods:
                    for it in shelf(page).items:
                        for pts, bank in list(dp.items()):
                            n = pts + (2 if it.kind == "relic" else 1)
                            dp[n] = min(dp.get(n, 10**9), bank + it.price)
                for n, bank in dp.items():
                    cash[n] = min(cash[n], bank)
            self.assertEqual(plan.optimistic_costs(known), tuple(min(cash[i:]) for i in range(28)))
        for bad in (((0, 1, 2),), ((1, 2, 4),), ((2, 3),), ((1, 1, 1),) * 4):
            with self.assertRaises(ValueError):
                plan.optimistic_costs(bad)

    def test_all_shelf_combinations_can_only_tighten(self):
        stars = list({tuple(sorted(row)) for row in product((1, 2, 3), repeat=3)})
        for rows in product(stars, repeat=3):
            before = plan.optimistic_costs(rows[:-1])
            after = plan.optimistic_costs(rows)
            self.assertTrue(all(a >= b for a, b in zip(after, before)))
        pages = ((1, 3, 1), (2, 2, 1), (2, 1, 1))
        self.assertEqual([47200 + plan.optimistic(12490, pages[:i]) for i in range(4)],
                         [51000, 50800, 50600, 50600])


class ShelfLimit(TestCase):
    def test_entry_requires_same_version_two_hud_reads_and_current_prices(self):
        for mutate in ("version", "offline", "manual", "mismatch", "relics", "prices", "sold", "observe_only"):
            ctx = entry()
            if mutate == "version":
                ctx.judge.sim.status.cn_version = "changed"
            elif mutate == "offline":
                ctx.judge.sim.ready = False
            elif mutate == "manual":
                ctx.r.step_mode = True
            elif mutate == "mismatch":
                ctx.eyes.hud.return_value["coins"] += 100
            elif mutate == "relics":
                ctx.eyes.hud.return_value["relics"] = None
            elif mutate == "prices":
                ctx.services["score_prices"] = {4}
            elif mutate == "sold":
                ctx.services["changed_shop"] = True
            else:
                ctx.opts.spend = False
            self.assertFalse(observed(ctx), mutate)
            self.assertNotIn("score_shop_entry", ctx.services)
            self.assertFalse(ctx.state.retreat)
        ctx = entry()
        ctx.r.look.return_value.page = "dlg_move"
        self.assertTrue(observed(ctx))
        self.assertNotIn("score_shop_entry", ctx.services)

    @patch.object(shop, "tap_wait")
    @patch.object(shop, "tap_key")
    def test_trip_eleven_closes_first_then_map_refund(self, tap, buy):
        ctx = in_shop()
        view = shelf()
        ctx.eyes.shop.side_effect = [view, deepcopy(view)]
        shop.on_shop(ctx, Obj(page="dlg_shop", img=object()))
        buy.assert_not_called()
        state = ctx.state
        self.assertTrue(state.restart and state.aborted and state.retreat)
        self.assertFalse(state.ended)
        self.assertEqual(ctx.opts.settle, 51000)
        self.assertEqual(tap.call_args.args[2], "shop.close")
        self.assertEqual(ctx.services["shop"].spent, 0)
        self.assertTrue(ctx.services["shop"].closing)
        event = next(call for call in ctx.log.event.call_args_list if call.args[0] == "abort_early")
        self.assertEqual(event.kwargs["upper"], 50800)
        shop.on_exit(ctx, Obj(page="dlg_shop_exit"))
        self.assertNotIn("shop", ctx.services)
        self.assertNotIn("score_shop_entry", ctx.services)
        with patch.object(world, "tap_key") as refund:
            world._retreat(ctx, Obj(page="map"), True)
            self.assertEqual(refund.call_args.args[2], "map.retreat")
            ctx.eyes.end_dialog.return_value = dict(three=False, refund=False, nopay=False)
            with self.assertRaises(world.Halt):
                world.on_end(ctx, Obj(page="dlg_end", img=object()))
            self.assertFalse(state.ended)
            ctx.eyes.end_dialog.return_value.update(refund=True)
            world.on_end(ctx, Obj(page="dlg_end", img=object()))
            self.assertTrue(state.ended)

    @patch.object(shop, "tap_key")
    def test_equal_optimistic_bound_keeps_playing(self, tap):
        ctx = in_shop()
        v = ctx.services["shop"]
        self.assertFalse(check(ctx, v, shelf((1, 1, 1))))
        self.assertEqual(len(v.verified_shelves), 1)
        self.assertFalse(ctx.state.retreat)
        tap.assert_not_called()

    @patch.object(shop, "tap_key")
    def test_later_shelf_keeps_original_bank(self, tap):
        ctx = in_shop()
        v = ctx.services["shop"]
        self.assertFalse(check(ctx, v, shelf((1, 1, 1))))
        v.refreshes = 1
        v.bought = [["random", 0, None, "support", 780]]
        ctx.state.join(9999)
        v.spent = 780 + 300
        v.coins = 12490 - v.spent
        self.assertTrue(check(ctx, v, shelf((1, 3, 2), v.coins)))
        self.assertEqual(v.verified_shelves, [(1, 1, 1), (1, 2, 3)])
        self.assertTrue(ctx.state.aborted)
        tap.assert_called_once()

    @patch.object(shop, "tap_key")
    def test_uncertain_or_changed_evidence_cannot_abort(self, tap):
        for reason in ("missing", "price", "one_read", "balance", "spent", "unknown", "account", "bought",
                       "skipped", "observe", "off", "refresh", "manual", "policy", "setting", "changed", "rejoin"):
            ctx = in_shop()
            v, view = ctx.services["shop"], shelf()
            if reason == "missing":
                ctx.services.pop("score_shop_entry")
            if reason == "price":
                view.items[0].price = 1820
            if reason == "balance":
                v.coins = view.coins = 12489
            if reason == "spent":
                v.spent = 1
            if reason == "unknown":
                view.items[0].stars = 0
            if reason == "account":
                ctx.state.relics.pop()
            if reason == "bought":
                v.batch_bought = [("relic", 1, 1170)]
            if reason == "skipped":
                v.refreshes = 1
            if reason in ("observe", "off"):
                ctx.opts.abort_early = reason
            if reason == "refresh":
                view.refresh = False
            if reason == "manual":
                ctx.r.step_mode = True
            if reason == "policy":
                ctx.opts.score_mode = "original"
            if reason == "setting":
                ctx.cfg["maze"]["abort_area_max"] = 4
            if reason == "changed":
                ctx.services["changed_shop"] = True
            if reason == "rejoin":
                ctx.state.took_over = True
            again = deepcopy(view)
            if reason == "one_read":
                again.items[1].stars = 1
            self.assertFalse(check(ctx, v, view, again), reason)
            self.assertFalse(ctx.state.retreat)
        tap.assert_not_called()


if __name__ == "__main__":
    main()
