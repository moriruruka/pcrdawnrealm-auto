"""换人特效、连续旧画面的回归，不连接设备。"""

from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import TeamScreen
from longniang_pcr.ops.runner import Runner, Halt


class TeamTransition(unittest.TestCase):
    def setUp(self):
        self.ctx = Obj(r=Mock(), log=Mock())
        self.ctx.r.verify_window.return_value = False
        self.seen = Obj(img=np.ones((100, 100, 3), dtype=np.uint8))
        self.full = [1, 2, 3, 4, 5]
        self.ed = team.Edit(
            0, phase="fill", diff=True, fill=[4, 5], want=self.full, drop_at=1, fast_same=True
        )
        self.ts = TeamScreen(members=[None, None, 1, 1, 1], member_units=[None, None, 1, None, 3])

    def tick(self):
        return team._drop_extra(self.ctx, self.seen, self.ts, self.ed, self.full)

    def test_blurred_portrait_kept_after_decoding(self):
        for _ in range(3):
            self.assertTrue(self.tick())
        self.assertTrue(self.ed.diff)
        self.ts.member_units[3] = 2
        self.assertFalse(self.tick())
        self.assertTrue(self.ed.diff)
        self.ctx.r.tap.assert_not_called()
        self.ctx.r.verify_window.assert_not_called()

    def test_persistent_unknown_replans_once_not_in_same_frame(self):
        for _ in range(4):
            self.assertTrue(self.tick())
        self.assertTrue(self.ed.diff_bad)
        self.assertFalse(self.ed.diff)
        self.assertEqual(self.ed.fill, self.full)
        self.ctx.r.tap.assert_not_called()
        self.ctx.r.verify_window.assert_called_once()

    def test_cache_never_overrules_a_visible_conflict(self):
        ts = TeamScreen(members=[1] * 5, member_units=[5, 4, 3, 2, 1])
        self.assertTrue(team._same_members(ts, self.full, None))
        for ids in ([5, 4, 3, 2, 6], [None, 4, 3, 2, 6], [5, 4, 3, 2, 2]):
            ts.member_units = ids
            self.assertFalse(team._same_members(ts, self.full, self.full))
        ts.member_units = [5, 4, 3, 2, None]
        self.assertTrue(team._same_members(ts, self.full, self.full))
        ts.boss_tab = 1
        self.assertFalse(team._same_members(ts, self.full, self.full))

    def test_stale_window_requires_another_observation(self):
        self.ctx.r.verify_window.return_value = True
        for _ in range(4):
            self.assertTrue(self.tick())
        self.assertTrue(self.ed.diff)
        self.ts.member_units[3] = 2
        self.assertFalse(self.tick())
        self.ctx.r.tap.assert_not_called()
        self.ctx.r.verify_window.assert_called_once()

    def test_recheck_uses_device_frame_without_tap(self):
        r = Runner.__new__(Runner)
        r.dev, r.log, r.check, r._drop_prefetch = Mock(), Mock(), Mock(), Mock()
        r.dev.grabber.name = "蓝叠窗口截图"
        r.alt_at, r.alt_shots, r._tap_at, r._window_tap = 0, 0, 1, 0
        img = np.zeros((160, 240, 3), dtype=np.uint8)
        img[:100] = 255
        r.dev.screenshot_alt.return_value = img.copy()
        self.assertFalse(r.verify_window(img))
        r.dev.screenshot_alt.return_value = 255 - img
        self.assertTrue(r.verify_window(img))
        self.assertEqual(r.alt_shots, 2)
        r.dev.use_alt_capture.assert_called_once()
        r.dev.screenshot_alt.side_effect = ValueError("fail")
        with self.assertRaises(Halt):
            r.verify_window(img)
