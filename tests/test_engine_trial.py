"""只向内存中的假引擎注入错误，状态和缓存全在临时目录内。"""
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch, Mock
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from longniang_pcr.sim import trial, request as R
from longniang_pcr.sim.availability import UnitCoverage
from longniang_pcr.sim.simulator import Simulator, READY
from longniang_pcr.judge.judge import Judge


class EngineTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        path = patch("longniang_pcr.paths.runtime_dir", return_value=self.root)
        path.start()
        self.addCleanup(path.stop)
        self.ids = tuple(range(100001, 100021))
        self.new = self.ids[-2]
        self.acc = Obj(units={i: Obj() for i in self.ids}, to_json=lambda: "account-A")
        units = {i: Obj(id=i, name=str(i), playable=True) for i in self.ids}
        self.gd = Obj(version="202612111840", units=units, npc={}, marks={}, guilds={}, relics={},
                      quests_for=lambda kind, area, level: [Obj(id=i) for i in [1, 2, 3, 4]]
                      if kind == "normal" and area == 1 else [])
        self.sim = self.service("desktop")
        self.plan = self.sim.warm_battles(self.acc, 5)
        self.sim._write_state()

    def service(self, label):
        s = Simulator({}, cache_path=self.root / (label + ".sqlite"))
        self.addCleanup(s.cache.close)
        s.status.state, s.status.owner, s.status.pid, s.status.port = READY, False, 8000, 12000
        s.status.cn_version = self.gd.version
        s.status.data_versions = [self.gd.version, "10000000"]
        s.status.program = "fake"
        s.gamedata = self.gd
        s.server = Obj(log_file=self.root / "empty.log")
        return s

    def engine(self, items, account=None, **kwargs):
        return [R.Outcome(False, "Unit Build Invalid") if self.new in b.team
                else R.Outcome(True, result=R.RESULT_LOSE) for b in items]

    def test_healthy_teams_without_wins_trigger_no_extra_work(self):
        with patch.object(self.sim, "run", return_value=[R.Outcome(True, result=R.RESULT_TIMEOUT)] * len(self.plan)) as run:
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        run.assert_called_once()
        self.assertEqual(self.sim.warm_failed, 0)
        self.assertEqual(self.sim.deferred_for(self.acc), ())

    def test_local_error_checked_with_controls_and_shared_with_worker(self):
        with patch.object(self.sim, "run", side_effect=self.engine) as run:
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        self.assertEqual(run.call_count, 4)
        first, second = [c.args[0] for c in run.call_args_list[-2:]]
        self.assertEqual(len(first), 7)
        self.assertNotEqual(first[0].quest, second[0].quest)
        self.assertNotEqual(first[0].seed, second[0].seed)
        self.assertFalse(set(first[0].team) & set(second[0].team))
        self.assertEqual(first[0], first[-1])
        self.assertEqual(second[0], second[-1])
        self.assertEqual(self.sim.warm_failed, 1)
        self.assertIn(str(self.new), self.sim.warm_notice())
        worker = self.service("worker")
        with patch.object(worker, "run", side_effect=AssertionError("不重复预热")):
            self.assertTrue(worker.warm_up(self.acc, 5))
        self.assertEqual(worker.deferred_for(self.acc), (self.new,))
        judge = Judge(worker, self.acc, {"judge": {"background": False}, "root": str(self.root)}, Mock())
        with patch.object(judge, "_start_gate"):
            judge.start()
        self.addCleanup(judge.close)
        self.assertFalse(judge.available(self.new))
        self.assertIn("复查", judge.coverage.reason(self.new))
        self.assertIn(self.new, judge.coverage.names)
        self.assertNotIn(self.new, judge.units)
        with patch.object(worker, "_post", side_effect=AssertionError("不应送出")):
            outcome = worker.run([self.plan[3]], self.acc)[0]
        self.assertFalse(outcome.ok)
        self.assertIn("复查", outcome.message)
        self.assertEqual(worker.cache.count(), 0)

    def test_different_accounts_programs_versions_and_restarts_retry(self):
        with patch.object(self.sim, "run", side_effect=self.engine):
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        change = Obj(units=self.acc.units, to_json=lambda: "account-B")
        self.assertEqual(self.sim.deferred_for(change), ())
        with patch.object(self.sim.status, "program", "updated"):
            self.assertEqual(self.sim.deferred_for(self.acc), ())
        with patch.object(self.sim.status, "data_versions", ["202612251730"]):
            self.assertEqual(self.sim.deferred_for(self.acc), ())
        self.sim.status.pid += 1
        self.assertEqual(self.sim.deferred_for(self.acc), ())
        with patch.object(self.sim, "run", return_value=[R.Outcome(True)] * len(self.plan)) as run:
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        run.assert_called_once()
        self.assertEqual(self.sim.warm_failed, 0)
        self.assertEqual(self.sim.warm_deferred, ())

    def test_stale_corrupt_or_unlisted_records_never_block_a_unit(self):
        key = self.sim.warm_key(self.acc)
        data = dict(pid=8000, port=12000, warm=key, warm_failed=1, warm_deferred=[self.new])
        for field, value in [('pid', 1234), ('port', 1234), ('warm', 'other'),
                             ('warm_failed', '1'), ('warm_failed', 0),
                             ('warm_deferred', [199999]), ('warm_deferred', "a"),
                             ('warm_deferred', list(self.ids)), ('warm_deferred', [True])]:
            self.assertFalse(self.sim.restore_warm({**data, field: value}, key))
        self.assertEqual(self.sim.deferred_for(self.acc), ())

    def test_transient_errors_and_timeouts_are_not_mistaken_for_unit_problems(self):
        for transient in [None, R.Outcome(False, "download failed"), R.Outcome(False, "网络连接错误"),
                          R.Outcome(False, "该场卡死过一次"), R.Outcome(False, "HTTP 500"),
                          R.Outcome(False, "模拟程序没有回答这一项"), R.Outcome(False, "")]:
            initial = self.engine(self.plan)
            initial[3] = transient
            evaluate = Mock(side_effect=AssertionError("不应追加复查"))
            self.assertEqual(trial.isolate(self.plan, initial, evaluate), ())
        with patch.object(self.sim, "run", side_effect=[initial, [transient]]) as run:
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.sim.warm_failed, 1)
        self.assertEqual(self.sim.deferred_for(self.acc), ())
        self.assertIn("保留原名单", self.sim.warm_notice())

    def test_one_transient_engine_error_heals_without_control_matches(self):
        with patch.object(self.sim, "run", side_effect=[self.engine(self.plan), [R.Outcome(True)]]) as run:
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.sim.warm_recovered, 1)
        self.assertEqual(self.sim.warm_failed, 0)
        self.assertEqual(self.sim.warm_deferred, ())

    def test_ambiguous_failure_never_filters_controls_or_recovered_units(self):
        initial = self.engine(self.plan)
        healthy = lambda t: [R.Outcome(True) for b in t]
        failing = lambda t: [R.Outcome(False, "Unit Build Invalid") for b in t]
        for evaluate in [healthy, failing, lambda t: [], lambda t: self.engine(t) if t[0].seed == 9601 else healthy(t),
                         lambda t: [R.Outcome(False, "other issue") if self.new in b.team else R.Outcome(True) for b in t]]:
            self.assertEqual(trial.isolate(self.plan, initial, evaluate), ())
        many = [R.Outcome(False, "Bad stage")] * len(self.plan)
        evaluate = Mock(side_effect=AssertionError("整批失败时不应排除角色"))
        self.assertEqual(trial.isolate(self.plan, many, evaluate), ())
        only_quest = healthy(self.plan)
        only_quest[-2] = R.Outcome(False, "Bad stage")
        self.assertEqual(trial.isolate(self.plan, only_quest, evaluate), ())

    def test_first_team_repeated_for_levels_is_checked_once(self):
        self.new = self.ids[0]
        with patch.object(self.sim, "run", side_effect=self.engine) as run:
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        self.assertEqual(run.call_count, 4)
        self.assertEqual(self.sim.warm_failed, 5)
        self.assertEqual(self.sim.deferred_for(self.acc), (self.new,))

    def test_download_failure_during_control_check_cancels_exclusion(self):
        def unstable(items, account=None, **kw):
            if items[0].seed == 9602:
                self.sim.net.tries_failed = 1
            return self.engine(items)
        with patch.object(self.sim, "run", side_effect=unstable):
            self.assertTrue(self.sim.warm_up(self.acc, 5))
        self.assertFalse(self.sim.warm_deferred)
        self.assertEqual(self.sim.warm_failed, 1)

    def test_stop_and_capped_run_do_not_add_diagnostics(self):
        with patch.object(self.sim, "run", side_effect=self.engine) as run:
            self.assertFalse(self.sim.warm_up(self.acc, 5, stop=lambda: True))
            run.assert_not_called()
            self.sim.cap(12)
            self.assertTrue(self.sim.warm_up(self.acc, 5))
            run.assert_called_once()
        self.assertFalse(self.sim.warm_deferred)

    def test_missing_data_and_engine_failure_are_reported_separately(self):
        self.acc.units.pop(self.ids[-1])
        c = UnitCoverage.read(self.gd, self.acc, (self.new, self.ids[-1], 99999))
        self.assertEqual(c.incompatible, {self.new})
        self.assertEqual(c.no_build, {self.ids[-1]})
        self.assertEqual(c.deferred, {self.new, self.ids[-1]})
        self.assertEqual(len(c.details()), 2)
        self.assertTrue(c.allows(self.ids[0]))
        self.assertFalse(c.allows(self.new))

    def test_recovery_does_not_spend_the_next_search_budget(self):
        self.sim.cap(35)
        self.assertEqual(self.sim._cap_take(10), 10)
        self.sim._in_warm = True
        try:
            self.assertIsNone(self.sim.cap_left())
            self.assertEqual(self.sim._cap_take(319), 319)
            self.sim._cap_back(50)
        finally:
            self.sim._in_warm = False
        self.assertEqual(self.sim.cap_left(), 25)

    def test_reconnected_server_revalidates_pending_lineup_and_owned_units(self):
        from longniang_pcr.sim.simulator import SimDown
        good, bad = self.plan[0], self.plan[3]
        owned = tuple(sorted((*good.team, self.new)))
        first = R.Battle(good.quest, 5, good.team, owned, (), 0, 1)
        self.gd.quests = {good.quest: Obj(id=good.quest)}
        def revive(*args, **kwargs):
            self.sim.status.pid += 1
            state = dict(warm=self.sim.warm_key(self.acc), port=self.sim.status.port,
                         pid=self.sim.status.pid, warm_failed=1, warm_deferred=[self.new])
            return self.sim.restore_warm(state, state["warm"])
        with patch.object(self.sim, "revive", side_effect=revive), \
                patch.object(R, "build", side_effect=lambda b, *a, **kw: {"owned": list(b.owned)}), \
                patch.object(self.sim, "_post", side_effect=[SimDown("test"), [{"Success": True, "Result": 0}]]) as post:
            results = self.sim.run([bad, first], self.acc)
        self.assertEqual([x.ok for x in results], [False, True])
        self.assertEqual(post.call_args.args[0], [{"owned": list(good.team)}])
        self.assertEqual(self.sim.cache.count(), 1)

    def test_judge_rechecks_after_reconnecting(self):
        judge = Judge(self.sim, self.acc, {"judge": {"background": False}, "root": str(self.root)})
        with patch.object(judge, "_start_gate"):
            judge.start()
        self.addCleanup(judge.close)
        self.assertTrue(judge.available(self.new))
        self.sim.status.pid += 1
        state = dict(warm=self.sim.warm_key(self.acc), port=self.sim.status.port,
                     pid=self.sim.status.pid, warm_failed=1, warm_deferred=[self.new])
        self.assertTrue(self.sim.restore_warm(state, state["warm"]))
        self.assertFalse(judge.available(self.new))
        self.sim.status.pid += 1
        judge._check_version()
        self.assertTrue(judge.available(self.new))
        self.assertIn(self.new, judge.units)

    def test_personal_scores_for_temporary_exclusions_never_replace_full_data(self):
        from longniang_pcr.judge import personal
        ids = set(self.ids)
        q = Obj(id=1, kind="extreme", enemies=[Obj(hp=500)])
        self.gd.quests = {1: q}
        self.gd.npc = {u: Obj() for u in ids}
        self.gd.quests_for = lambda *args: [q]
        original = personal.identity(self.sim, self.acc, 5)
        path = personal.path_for(self.root, original)
        self.assertNotIn("deferred", original)
        state = dict(warm=self.sim.warm_key(self.acc), port=self.sim.status.port,
                     pid=self.sim.status.pid, warm_failed=1, warm_deferred=[self.new])
        self.assertTrue(self.sim.restore_warm(state, state["warm"]))
        def play(bs, *args, **kwargs):
            self.assertTrue(all(self.new not in b.team for b in bs))
            return [R.Outcome(True, result=0, frames=200+sum(b.team) % 20, damage=500) for b in bs]
        with patch.object(self.sim, "run", side_effect=play):
            partial = personal.train(self.root, self.sim, self.acc, 5, Mock(), lambda msg: None)
        self.assertNotEqual(partial, path)
        self.assertFalse(path.exists())
        self.assertEqual(set(personal.read(self.root, self.sim, self.acc, 5)[1]), ids - {self.new})
        self.sim.status.pid += 1
        self.assertFalse(personal.read(self.root, self.sim, self.acc, 5))
        scores = {"1": {str(u): 0.42 for u in ids}}
        personal._save(path, dict(identity=original, z=scores))
        full = path.read_bytes()
        self.assertEqual(set(personal.read(self.root, self.sim, self.acc, 5)[1]), ids)
        self.sim.status.pid -= 1
        with patch.object(self.sim, "run", side_effect=AssertionError("已有评分不应重训")):
            active = personal.train(self.root, self.sim, self.acc, 5, Mock(), lambda msg: None)
        self.assertEqual(active, path)
        self.assertEqual(path.read_bytes(), full)
        result = personal.read(self.root, self.sim, self.acc, 5)
        self.assertNotIn(self.new, result[1])
        self.assertEqual(set(result[1].values()), {0.42})


if __name__ == "__main__":
    unittest.main()
