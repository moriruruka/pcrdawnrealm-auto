"""同一张票内的前两层硬重开预算。模拟地图和出发，无游戏交互。"""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze import map as maze_map, session
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import Route
from longniang_pcr.maze.state import LapResult


class HardRestarts(unittest.TestCase):
    def setUp(self):
        self.runner = SimpleNamespace(log=Mock())
        opts = RunOptions(queue=[("刷分", 2)], spend=True, marks1=True, shop2=True, ex4=True, settle=51000)
        cfg = dict(maze=dict(max_restarts_reroll=20, hard_restart_areas="1,2", hard_restart_max=4,
                             rest_between=[0, 0]))
        self.session = session.Session(self.runner, {}, opts, cfg, None, None)

    @patch.object(session.console, "progress")
    def test_session_budget_and_reset(self, _progress):
        # 12 月 30 日前七趟的退回层数。跟着再跑一张无解的图，检查第五次能否放行。
        cases = iter((4, 1, 2, 2, 4, 4, 2, 1, 1, "完成"))
        starts = []
        fallback = Route([(1, 316)], value=2000, kinds=["relic"])

        def run(loop):
            ctx = loop.ctx
            area = next(cases)
            self.assertNotIn("shop", ctx.services)
            ctx.services["shop"] = "这次出发的临时状态"
            starts.append(ctx.services["hard_restarts"])
            if area == 4:
                return LapResult(restart=True, abort=True)
            if area != "完成":
                ctx.state.area = area
                blocked = Route([(1, 316)], ok=False, why="没有满足条件的路")
                if not maze_map._accept(ctx, blocked, 1, [316]):
                    self.assertTrue(ctx.state.restart)
                    return LapResult(restart=True)
                self.assertIs(ctx.state.route, fallback)
                self.assertFalse(ctx.state.retreat)
            return LapResult(cleared=True, at_final=True, score=51200, score_actual=True,
                             state={"passes_before": 1})

        with patch.object(session.Loop, "run", run), patch.object(maze_map, "_plan", return_value=fallback):
            result = self.session.run()
        self.assertEqual(starts, [0, 0, 1, 2, 3, 3, 3, 4, 0, 1])
        events = self.runner.log.event.call_args_list
        self.assertEqual([x.kwargs["n"] for x in events if x.args == ("reroll_hard",)], [1, 2, 3, 4, 1])
        self.assertEqual([x.kwargs["n"] for x in events if x.args == ("reroll_hard_capped",)], [4])
        self.assertEqual(result.cleared, 2)
        self.assertEqual(self.session.opts.settle, 51000)

    @patch.object(session.console, "progress")
    def test_below_target_preserves_budget_and_soak_completion_resets_it(self, _progress):
        self.session._hard_restarts = 3
        with patch.object(session.Loop, "run", side_effect=[
                LapResult(state={"settled": "redo"}, score=50800, at_final=True),
                LapResult(state={"settled": "soak"}, at_final=True)]):
            self.session._trip("咲恋救济院", 1, 2, False)
            self.assertEqual(self.session._hard_restarts, 3)
            self.session._trip("咲恋救济院", 1, 2, False)
            self.assertEqual(self.session._hard_restarts, 0)
