"""录入决策的边界与反例，全部离线运行。"""

from itertools import combinations
from math import comb
from pathlib import Path
import random
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.judge import choice as C, judge as J, search as S
from longniang_pcr.maze import battle
from longniang_pcr.maze.state import Fight, RunState
from longniang_pcr.ops.vision.enemy import _lineup_hint


class Marks(unittest.TestCase):
    def test_random_without_replacement(self):
        ctx = Obj(targets=[Obj(weight=0.35, quest=1), Obj(weight=0.65, quest=2)])
        rng = random.Random(76)
        for n in range(1, 10):
            pool = tuple(range(n))
            for _ in range(20):
                gains = {i: {1: rng.randrange(20) / 5, 2: rng.random() * 2} for i in pool}
                for k in range(1, n + 2):
                    got = C.mark_value(ctx, C.MarkSpec("random", k, pool), gains)
                    expected = sum(
                        sum(t.weight * max(gains[i][t.quest] for i in g) for t in ctx.targets)
                        for g in combinations(pool, min(n, k))
                    ) / comb(n, min(n, k))
                    self.assertAlmostEqual(got, expected, places=10)

    def test_three_instead_of_two_can_reverse_preference(self):
        ctx = Obj(targets=[Obj(weight=1, quest=1)])
        gains = {u: {1: v} for u, v in enumerate((0, 0, 0, 1, 0.6, 0.6, 0.6, 0.6))}

        def vals(k):
            specs = [C.MarkSpec("random", k, pool) for pool in ((0, 1, 2, 3), (4, 5, 6, 7))]
            return C.specs_values(ctx, specs, gains)

        self.assertEqual(vals(2), [0.5, 0.6])
        self.assertEqual(vals(3), [0.75, 0.6])
        self.assertEqual(C.mark_value(ctx, C.MarkSpec("select", 1, (0, 1, 2, 3)), gains), 1)
        self.assertEqual(C.mark_value(ctx, C.MarkSpec("random", 3, ()), gains), 0)
        self.assertEqual(C.mark_value(ctx, C.MarkSpec("random", 3, (0, 0, 3, 99)), gains), 1)
        self.assertTrue(all(item.count == 3 for item in J.MARK_TILE))

    def test_merged_requests_do_not_share_owned_units(self):
        class Sim:
            count = 0
            records = []

            def run(self, jobs, account, deadline, boss_hp):
                self.count += 1
                self.records.extend((r.quest, r.team, r.owned, r.seed, boss_hp) for r in jobs)
                return [Obj(ok=True, result=S.RESULT_WIN, frames=500 + r.team[-1] * 30) for r in jobs]

        sim = Sim()
        roster = (1, 2, 3, 4, 5, 6, 7)
        sit = S.Situation.of(roster, [], 2000, 5, [2])
        ctx = C.Ctx(
            sim,
            None,
            sit,
            [(q, 1, S.QuestInfo(q, q == 100, 2000)) for q in (100, 101, 102, 103)],
            lambda q: {},
        )
        for t in ctx.targets:
            t.team = (1, 2, 3, 4, 5)
            t.weak = [3, 5, 4, 1, 2]
        people = [9, 10, 11, 12]
        old = C.person_gains(ctx, people, C.Budget(), positions=2)
        before = sim.records[:]
        old_calls = sim.count
        sim.records.clear()
        sim.count = 0
        ctx.batch_people = True
        new = C.person_gains(ctx, people, C.Budget(), positions=2)
        self.assertEqual(old, new)
        self.assertEqual(sorted(sim.records), sorted(before))
        self.assertLess(sim.count, old_calls)
        for q, team, owned, seed, boss in sim.records:
            self.assertEqual(set(owned), set(roster) | {team[-1]})
            self.assertEqual(boss, q == 100)


class Relics(unittest.TestCase):
    def test_each_simulated_loadout_and_boss_request_is_preserved(self):
        class Sim:
            def __init__(self):
                self.calls = 0
                self.jobs = []

            def run(self, jobs, account, deadline, boss_hp):
                self.calls += 1
                self.jobs.extend((r.quest, r.team, r.owned, r.relics, r.coins, r.seed, boss_hp) for r in jobs)
                return [
                    Obj(ok=True, result=S.RESULT_WIN, frames=1000 + sum(r.team) - sum(r.relics)) for r in jobs
                ]

        sit = S.Situation.of([1, 2, 3, 4, 5, 6, 7], [100, 200], 6800, 5)

        def run(flag, quick):
            sim = Sim()
            ctx = C.Ctx(
                sim, None, sit, [(q, 1, S.QuestInfo(q, q == 1, 200)) for q in [1, 2, 3, 4]], lambda q: {}
            )
            for t in ctx.targets:
                t.team = (1, 2, 3, 4, 5)
                t.weak = [1, 5, 2, 4, 3]
            ctx.batch_relics = flag
            values = C.relic_values(ctx, [21, 22, 23], C.Budget() if quick else None)
            self.assertEqual(ctx.sims, len(sim.jobs))
            for q, _, owned, relics, cash, seed, boss in sim.jobs:
                self.assertEqual(owned, sit.roster)
                self.assertEqual(len(relics), 3)
                self.assertIn(relics[0], [21, 22, 23])
                self.assertEqual(relics[1:], sit.relics)
                self.assertEqual(cash, 6800)
                self.assertEqual(q == 1, boss)
            return values, sorted(sim.jobs), sim.calls

        old = run(False, True)
        new = run(True, True)
        self.assertEqual(old[:2], new[:2])
        self.assertEqual(new[2] * 6, old[2])
        self.assertEqual(run(False, False), run(True, False))


class Speed(unittest.TestCase):
    def test_complete_same_seed_winners_only(self):
        leaders = [S.Score((n,), win=1.0, seeds=5) for n in (1, 2, 3)]
        qs = [7701, 7702]
        memo = {}
        for q in qs:
            for team, times in zip(leaders, ([10, 10, 10, 10, 30], [11] * 5, [9] * 5)):
                for seed, sec in zip(S.SEEDS, times):
                    memo[(team.team, q, seed)] = Obj(ok=True, won=True, seconds=sec)

        def pick():
            return S.verified_fastest(leaders, qs, memo).team

        self.assertEqual(pick(), (3,))
        m = (leaders[-1].team, qs[-1], S.SEEDS[-1])
        memo[m].won = False
        self.assertEqual(pick(), (2,))
        del memo[m]
        self.assertEqual(pick(), (2,))
        leaders[1].seeds = 4
        self.assertEqual(pick(), (1,))
        leaders[1].seeds = 5
        leaders[0].win = 0.8
        self.assertEqual(pick(), (1,))
        self.assertEqual(S.mean_finalist([[8, 9], [8, 9], [8, None], [1, float("nan")], [1]]), 0)

    def test_single_boss_history_warns_once_per_run(self):
        from longniang_pcr.judge.misses import MissBook

        j = J.Judge.__new__(J.Judge)
        j.miss = MissBook()
        j.log = Mock()
        q = 770332001
        rec = {"赢": True}
        j.miss.note(q, 0.783)
        self.assertIn("78%", j._warn_boss(q, rec, "已复核"))
        self.assertEqual(rec["失信"], 1)
        next_pred = {"赢": True}
        self.assertEqual(j._warn_boss(q, next_pred, "已复核"), "已复核")
        self.assertEqual(next_pred["失信"], 1)
        j.miss.reset_said()
        self.assertIn("78%", j._warn_boss(q, rec, "已复核"))
        self.assertEqual(j._warn_boss(q + 1, rec, "其他"), "其他")
        j.miss.data[str(q)] = {"n": "坏记录"}
        self.assertFalse(j.miss.risky(q))

    def test_policy_opt_in(self):
        j = J.Judge.__new__(J.Judge)
        j.score_mode, j.search_mode, j.objective, j.difficulty = "steady", "standard", "speed", 5
        s = RunState(guild="咲恋救济院")
        self.assertTrue(j._score_search(s))
        for k, v in (("took_over", True), ("unknown_joins", 1), ("history_unseen", True), ("guild", "其他")):
            s = RunState(guild="咲恋救济院")
            setattr(s, k, v)
            self.assertFalse(j._score_search(s))
        for k, v in (
            ("score_mode", "original"),
            ("search_mode", "onnx_cpu"),
            ("objective", "robust"),
            ("difficulty", 4),
        ):
            old = getattr(j, k)
            setattr(j, k, v)
            self.assertFalse(j._score_search(RunState(guild="咲恋救济院")))
            setattr(j, k, old)


class Lineups(unittest.TestCase):
    def setUp(self):
        self.j = J.Judge.__new__(J.Judge)
        self.j.difficulty = 5
        self.j.gd = Mock()
        self.s = RunState(area=4)
        self.f = Fight(kind="extreme")
        self.seen = Obj(img=np.zeros((720, 1280, 3), np.uint8))
        self.ctx = Obj(state=self.s, judge=Mock(), r=Mock(), eyes=Mock(), log=Mock())
        self.ctx.judge.quest_of.return_value = None
        self.ctx.judge.lineup_quest.return_value = 32
        self.hint = dict(lineup_hint="lineup_curse", hint_name="诅咒装置", bar=False, name=None)

    def test_weak_or_displaced_patches(self):
        img = self.seen.img
        tmpl = np.random.default_rng(13).integers(0, 256, size=(80, 80), dtype=np.uint8)
        key = "lineup_curse"
        img[150:230, 200:280] = tmpl[:, :, None]
        book = Obj(
            marks={key: dict(rect=[200, 150, 80, 80])},
            tmpl={key: tmpl},
            find_mark=lambda *args: (0.71, (200, 150, 80, 80)),
        )
        self.assertTrue(_lineup_hint(book, img, key, 0.71, 0.22))
        self.assertFalse(_lineup_hint(book, img, key, 0.68, 0.22))
        self.assertFalse(_lineup_hint(book, img, key, 0.71, 0.20))
        self.assertFalse(_lineup_hint(book, img, "lineup_hen", 1, 1))
        book.marks[key]["rect"][0] = 230
        self.assertFalse(_lineup_hint(book, img, key, 0.71, 0.22))
        book.marks[key]["rect"][0] = 200
        img[150:230, 200:280] = 0
        self.assertFalse(_lineup_hint(book, img, key, 0.91, 0.4))

    def test_require_unique_five_enemy_signature(self):
        names = ("持盾哥布林", "纯的暗影", "凯露（新年）的暗影", "淘气恶魔", "治愈·遗物")
        qs = [
            Obj(id=i, enemies=[Obj(name=s) for s in arr]) for i, arr in enumerate((names[-2:], names, names))
        ]
        self.j.gd.quests_for.return_value = qs[:1]
        self.assertIsNone(self.j.lineup_quest(4, "lineup_heal"))
        self.j.gd.quests_for.return_value = qs[:2]
        self.assertEqual(self.j.lineup_quest(4, "lineup_heal"), 1)
        self.assertIsNone(self.j.lineup_quest(4, "lineup_bomb"))
        self.j.gd.quests_for.return_value = qs
        self.assertIsNone(self.j.lineup_quest(4, "lineup_heal"))
        self.j.gd.quests_for.return_value = qs[:2]
        self.j.difficulty = 4
        self.assertIsNone(self.j.lineup_quest(4, "lineup_heal"))

    def read(self, **overrides):
        self.ctx.eyes.enemy.return_value = dict(self.hint, **overrides)
        return battle._read_enemy(self.ctx, self.seen, self.f)

    def test_low_score_requires_confirmation(self):
        self.assertFalse(self.read())
        self.assertFalse(self.f.enemy_read)
        self.ctx.judge.lineup_quest.assert_not_called()
        self.assertTrue(self.read())
        self.assertEqual(self.f.quest, 32)
        self.assertEqual(self.f.enemy, "诅咒装置")
        self.ctx.r.pause.assert_called_once()

    def test_unstable_or_normal_falls_back(self):
        for i in range(battle.ENEMY_TRIES + 1):
            done = self.read(lineup_hint="lineup_curse" if i % 2 else "lineup_bomb")
            if done:
                break
        self.assertTrue(done)
        self.assertIsNone(self.f.quest)
        self.f = Fight(kind="normal")
        self.assertTrue(self.read())
        self.ctx.judge.lineup_quest.assert_not_called()

    def test_name_disagreement_does_not_override(self):
        self.assertTrue(self.read(name="其他装置"))
        self.ctx.judge.lineup_quest.assert_not_called()
        self.assertIsNone(self.f.quest)


if __name__ == "__main__":
    unittest.main()
