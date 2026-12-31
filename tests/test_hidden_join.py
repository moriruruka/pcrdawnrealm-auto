"""只在地图人数和名单差一人时，用编队页复核隐藏的加入行。"""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze import map as maze_map, team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, RunState


class HiddenJoin(unittest.TestCase):
    def setUp(self):
        self.s = RunState(roster=list(range(1, 24)), fight=Fight(kind="extreme"))
        self.ctx = Ctx(Mock(), self.s, RunOptions(), {}, judge=Mock(), eyes=Mock())
        self.ctx.judge.available.return_value = True
        self.ctx.eyes.names.name.return_value = "凯露（超负荷）"
        self.known = ListCard(0, 1, False, False, (0, 0, 1, 1), 226, False, .97)
        self.hidden = replace(self.known, cid=1, unit=121101)
        self.ed = team.Edit(0, phase="scan")

    def hud(self, n):
        self.ctx.eyes.hud.return_value = dict(chars=n, relics=0, coins=9440, chests=6)
        maze_map._read_hud(self.ctx, SimpleNamespace(img=None))

    def check(self, *cards, tab="all"):
        return team._check_missing_join(self.ctx, TeamScreen(tab=tab, cards=[self.known, *cards]), self.ed)

    def test_fill_once_without_clicks(self):
        self.hud(24)
        self.assertTrue(self.check(self.hidden))
        self.assertEqual(self.s.unknown_joins, 1)
        self.assertFalse(self.check(self.hidden))
        self.assertFalse(self.check(self.hidden))
        self.assertEqual(self.s.roster.count(121101), 1)
        self.assertTrue(self.s.check_counts())
        self.assertEqual(self.s.unknown_joins, 0)
        self.ctx.r.pause.assert_called_once()
        self.ctx.r.tap.assert_not_called()
        self.assertNotIn("missing_join", self.ctx.services)

    def test_one_bad_read_cancels(self):
        self.hud(24)
        self.assertTrue(self.check(self.hidden))
        self.assertFalse(self.check(replace(self.hidden, unit=121201)))
        self.assertFalse(self.check(self.hidden))
        self.assertNotIn(121101, self.s.roster)
        self.assertEqual(self.s.unknown_joins, 1)

    def test_reject_ambiguous_cached_or_borrowed(self):
        self.hud(24)
        for fields in (dict(unit=None), dict(selected=True), dict(busy=True), dict(borrowed=True),
                       dict(borrowed=None), dict(direct_score=.94), dict(direct_score=0),
                       dict(direct_score=float("nan"))):
            self.ed = team.Edit(0)
            self.assertFalse(self.check(replace(self.hidden, **fields)))
        self.ed = team.Edit(0)
        self.assertFalse(self.check(self.hidden, replace(self.hidden, cid=2, unit=123)))
        self.ed = team.Edit(0)
        self.assertFalse(self.check(self.hidden, tab="wind"))
        self.ed = team.Edit(0)
        self.ctx.judge.available.return_value = False
        self.assertFalse(self.check(self.hidden))
        self.ctx.r.pause.assert_not_called()

    def test_no_map_gap_or_explicitly_unreadable(self):
        self.hud(23)
        self.assertFalse(self.check(self.hidden))
        self.s.join(None)
        self.hud(24)
        self.assertFalse(self.check(self.hidden))
        self.hud(25)
        self.assertFalse(self.check(self.hidden))
        self.ctx.r.pause.assert_not_called()
