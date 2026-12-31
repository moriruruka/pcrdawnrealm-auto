"""新角色从识别到选队的回归。全部用合成名单，不读取账号，不操作游戏。"""
import contextlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from longniang_pcr.account import scan
from longniang_pcr.judge import choice, pools
from longniang_pcr.judge.judge import Judge
from longniang_pcr.maze import depart, reward, team
from longniang_pcr.maze.common import Halt
from longniang_pcr.maze.state import Fight, RunState
from longniang_pcr.sim import request as req
from longniang_pcr.sim.availability import UnitCoverage, prepare_batch
from longniang_pcr.sim.simulator import READY, Simulator


NEW = 136301
OLD = (100101, 100201, 100301, 100401, 100501, 100601)
FUTURE = 166601
BOXES = [(x - 61, 566, 122, 46) for x in (271, 641, 1011)]


def sample_data():
    units = {u: Obj(id=u, name=f"角色{u}", playable=True) for u in (*OLD, NEW)}
    data = Obj(units=units, npc={u: Obj() for u in OLD[1:]}, version="test", relics={},
               marks={}, guilds={}, quests={1: Obj(id=1)}, quests_for=lambda *_: [Obj(id=1)])
    account = Obj(units={OLD[0]: Obj(), OLD[1]: Obj(), FUTURE: Obj()})
    return data, account


class Compatibility(unittest.TestCase):
    def setUp(self):
        self.gd, self.account = sample_data()
        self.c = UnitCoverage.read(self.gd, self.account)
        self.log = Mock()
        self.sim = Obj(ready=True, gamedata=self.gd, status=Obj(cn_version="test", state=READY))
        self.j = Judge(self.sim, self.account, {"judge": {"background": False}, "root": str(ROOT / "tests")}, self.log)
        with patch.object(self.j, "_start_gate"):
            self.j.start()
        self.s = RunState(roster=list(OLD[:3]), fight=Fight(kind="extreme", quest=1))
        self.ctx = Obj(state=self.s, judge=self.j, log=self.log, r=Mock(), services={}, eyes=Mock(),
                       opts=Obj(boss3=False), cfg={"maze": {"start_coins": 5000}}, keep_going=Mock())
        self.seen = Obj(img=object(), page="recruit_pick")

    def test_unknown_avatar_cannot_be_written_to_older_costume(self):
        units = {1: scan.Unit(1, "美空")}
        faces = Mock()
        faces.identify.return_value = (NEW, .99)
        uid, why = scan.identify(units, faces, "美空", object(), None, None)
        self.assertIsNone(uid)
        self.assertIn("136301", why)
        known = {"美空": 1}
        self.assertEqual(scan.confirmed_identity(units, known, uid, why, "美空"), (1, "全名"))
        self.assertIsNone(scan.confirmed_identity(units, known, 1, "名字", "美空(圣诞节)")[0])
        self.assertEqual(scan.confirmed_identity(units, known, 1, "名字", ""), (1, "名字"))
        self.assertEqual(scan.confirmed_identity(units, {"美空（圣诞节）": NEW}, 1, "名字",
                                                 "美空(圣诞节)"), (NEW, "全名"))

    def test_missing_is_distinct_from_unknown_and_from_borrowed(self):
        self.assertEqual(self.c.no_build, {NEW})
        self.assertEqual(self.c.not_listed, {FUTURE})
        self.assertEqual(self.c.usable, set(OLD))
        self.assertNotIn(NEW, self.j.units)
        self.assertIn(NEW, self.c.names)
        self.assertTrue(self.c.allows(OLD[0]))
        self.assertFalse(self.c.allows(OLD[0], True))
        self.assertTrue(self.c.allows(OLD[2], True))
        self.assertFalse(self.c.allows(FUTURE))
        self.assertIn(str(NEW), self.c.reason(NEW))
        self.assertEqual(len(self.c.details()), 2)

    def test_returns_automatically_on_next_account_or_data_load(self):
        self.account.units[NEW] = Obj()
        after = UnitCoverage.read(self.gd, self.account)
        self.assertTrue(after.allows(NEW))
        self.assertFalse(after.allows(NEW, True))
        self.account.units.pop(NEW)
        self.gd.npc[NEW] = Obj()
        after = UnitCoverage.read(self.gd, self.account)
        self.assertTrue(after.allows(NEW))
        self.assertTrue(after.allows(NEW, True))
        self.assertEqual(after.no_build, set())

    def test_recruit_skips_unavailable_and_preserves_card_indices(self):
        for index in range(3):
            cards = [OLD[3], OLD[4]]
            cards.insert(index, NEW)
            with patch.object(self.j, "_live", return_value=contextlib.nullcontext()), \
                    patch.object(self.j, "_ctx", return_value=Obj(sims=1)), \
                    patch.object(choice, "find_bases"), \
                    patch.object(choice, "unit_values", return_value=[1., 2.]) as score:
                a = self.j.pick_unit(self.s, cards)
            self.assertEqual(score.call_args.args[1], [OLD[3], OLD[4]])
            self.assertEqual(a.index, cards.index(OLD[4]))
            self.assertIn("136301", a.reason)
            self.assertEqual(a.ranking[0]["第几项"], a.index + 1)

    def test_one_eligible_and_no_eligible_recruit(self):
        with patch.object(self.j, "_live", side_effect=AssertionError("不应模拟")):
            self.assertEqual(self.j.pick_unit(self.s, [NEW, None, OLD[4]]).index, 2)
            self.assertEqual(self.j.pick_unit(self.s, [NEW, OLD[1], None]).index, 1)
            a = self.j.pick_unit(self.s, [NEW, FUTURE, None])
            self.assertEqual(a.index, 0)
            self.assertIn("暂不模拟", a.reason)
            self.s.join(NEW)
            self.assertNotIn(NEW, self.j.situation(self.s).roster)

    def test_recruit_click_uses_right_column_and_does_not_shift_choice(self):
        self.s.tmp.settle_tries = reward.SETTLE_WAITS
        self.ctx.eyes.choose_buttons.return_value = BOXES[:2]
        self.ctx.eyes.recruits.return_value = [Obj(unit=u) for u in (NEW, FUTURE, OLD[-1])]
        self.ctx.eyes.names.name.side_effect = str
        with patch.object(reward, "tap_wait", return_value="tapped") as tap:
            reward.on_recruit(self.ctx, self.seen)
        self.assertEqual(tap.call_args.args[2], BOXES[2])
        self.assertIn(OLD[-1], self.s.roster)
        self.assertNotIn(FUTURE, self.s.roster)

    def test_roster_keeps_raw_count_and_filters_for_all_search_paths(self):
        self.s.roster = [*OLD, NEW, FUTURE]
        self.s.borrowed = [OLD[0], OLD[1], NEW]
        with patch.object(self.j, "_live", return_value=contextlib.nullcontext()), \
                patch.object(self.j, "_one", return_value=Obj(teams=[list(OLD[1:])])) as one:
            self.j.team(self.s)
        sit = one.call_args.args[0]
        self.assertEqual(set(sit.roster), set(OLD[1:]))
        self.assertEqual(sit.borrowed, (OLD[1],))
        self.assertEqual(len(self.s.roster), 8)
        self.assertEqual(set(self.j._pool(self.account.units, pools.MarkOption("random", 3, "all"), [])), set(OLD))
        self.j.situation(self.s)
        deferred = [c for c in self.log.event.call_args_list if c.args[0] == "unit_deferred"]
        self.assertEqual(len(deferred), 3)

    def test_empty_eligible_list_skips_background_jobs(self):
        self.s.roster = [NEW, FUTURE]
        self.j.background_on = True
        self.assertFalse(self.j.team(self.s).teams)
        self.assertFalse(self.j.prepare_retry(self.s))
        self.assertFalse(self.j.pre_marks(self.s))
        self.j.precompute(self.s)
        self.s.area = 3
        self.assertFalse(self.j.pre_boss(self.s))
        self.assertFalse(self.j._queue)

    def test_just_two_valid_opening_cards_halts_before_tapping(self):
        seats = [Obj(unit=u) for u in [OLD[0], NEW, OLD[1], FUTURE]]
        with self.assertRaisesRegex(Halt, "至少需要 3 人"):
            depart._ask_opening(self.ctx, self.seen, seats)
        self.ctx.r.tap.assert_not_called()

    def test_cannot_keep_unavailable_team(self):
        self.s.team_now_hands = 0
        self.ctx.r = Obj(hands=None, hand_asks=[])
        self.s.team_now = list(OLD[:4]) + [NEW]
        self.assertIsNone(team._team_now(self.ctx))
        self.s.team_now = list(OLD[:5])
        self.assertEqual(team._team_now(self.ctx), self.s.team_now)
        self.s.borrowed = [OLD[0]]
        self.assertIsNone(team._team_now(self.ctx))

    def test_scanned_borrowed_card_replaces_unusable_old_plan(self):
        self.s.fight.teams = [list(OLD[:5])]
        edit = team.Edit(boss_tab=0)
        edit.tabs = ["all"]
        edit.pool = [("all", i, i, u) for i, u in enumerate(OLD)]
        edit.lent.add(0)
        def decide(ctx, tabs):
            self.assertFalse(ctx.state.fight.teams)
            ctx.state.fight.teams = [list(OLD[1:])]
            return True
        with patch.object(team, "decide", side_effect=decide):
            team._plan(self.ctx, self.seen, Obj(members=[]), edit)
        self.assertEqual(self.s.borrowed, [OLD[0]])
        self.assertEqual(edit.queue, [("add", i) for i in range(1, 6)])

    def test_batch_rejects_unbuildable_team_without_changing_good_team(self):
        mixed = [req.Battle(1, 5, team, (NEW, *OLD), (), 0, i, (OLD[0],))
                 for i, team in enumerate(((NEW,), (OLD[0],), OLD[1:], (FUTURE,), ()))]
        clean, errors = prepare_batch(mixed, self.c)
        self.assertEqual(set(errors), {0, 1, 3, 4})
        self.assertIn("借用卡", errors[1])
        self.assertEqual(clean[2].team, OLD[1:])
        self.assertEqual(clean[2].owned, OLD[1:])
        self.assertEqual(clean[2].borrowed, ())
        self.assertIn(NEW, mixed[2].owned)

    def test_aggregate_run_never_sends_invalid_team_or_caches_its_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            sim = Simulator({}, cache_path=Path(tmp) / "probe.sqlite")
            sim.status.state = READY
            sim.status.owner = False
            sim.server = Obj(log_file=Path(tmp) / "isolated.log")
            sim.gamedata = self.gd
            try:
                requested = [req.Battle(1, 5, team, (NEW, *OLD), (), 0, i) for i, team in enumerate(((NEW,), OLD[:5], (FUTURE,)))]
                with patch.object(sim, "_account_fp", return_value="sample"), \
                        patch.object(req, "build", side_effect=lambda b, *a, **kw: {"ids": list(b.team)}) as built, \
                        patch.object(sim, "_post", return_value=[{"Success": True, "Result": 0}]) as post:
                    first = sim.run(requested, self.account)
                    second = sim.run(requested, self.account)
                    clean = req.Battle(1,5,OLD[:5], OLD, (),0,1)
                    cached = sim.run([clean], self.account)
                    self.assertTrue(cached[0].won)
                self.assertEqual([o.ok for o in first], [False, True, False])
                self.assertEqual([o.ok for o in second], [False, True, False])
                self.assertEqual(sim.hits, 2)
                self.assertEqual(sim.cache.count(), 1)
                self.assertEqual(built.call_count, 1)
                self.assertEqual(post.call_count, 1)
                self.assertEqual(post.call_args.args[0], [{"ids": list(OLD[:5])}])
                self.assertEqual(built.call_args.args[0].owned, OLD)
            finally:
                sim.cache.close()

    def test_other_errors_still_surface(self):
        with tempfile.TemporaryDirectory() as tmp:
            sim = Simulator({}, cache_path=Path(tmp) / "probe.sqlite")
            sim.status.state = READY
            sim.status.owner = False
            sim.server = Mock()
            sim.gamedata = self.gd
            try:
                b = req.Battle(99001,5,OLD[:5],OLD,(),0,42)
                with patch.object(sim, "_account_fp", return_value="s"), self.assertRaises(KeyError) as err:
                    sim.run([b], self.account)
                self.assertEqual(err.exception.args[0], 99001)
            finally:
                sim.cache.close()

    def test_warmup_excludes_missing_ids(self):
        sim = Obj(gamedata=self.gd)
        plan = Simulator.warm_battles(sim, self.account, 5)
        self.assertEqual({u for b in plan for u in b.team}, set(OLD))

    def test_all_visible_and_missing_choice_columns(self):
        for missing in range(3):
            for choice_index in range(3):
                buttons = [b for i, b in enumerate(BOXES) if i != missing]
                box, guessed = reward.choice_box(buttons[::-1], choice_index)
                self.assertEqual(tuple(box), BOXES[choice_index])
                self.assertEqual(guessed, missing == choice_index)
        with self.assertRaises(ValueError):
            reward.choice_box([BOXES[0]], 2)
        with self.assertRaises(ValueError):
            reward.choice_box([BOXES[0], BOXES[0]], 1)
        with self.assertRaises(ValueError):
            reward.choice_box([BOXES[0], (580, 610, 122, 46)], 2)
        with self.assertRaises(Halt):
            reward._target(self.ctx, self.seen, [(0, 0, 100, 40)], 1)
        self.ctx.r.tap.assert_not_called()
