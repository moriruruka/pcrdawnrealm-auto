"""局部画面延迟与高速截图复查。只用合成图，不连接设备。"""
from pathlib import Path
import sys
import time
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.ops.runner import Halt, Runner, Seen


class WindowLag(unittest.TestCase):
    def setUp(self):
        self.img = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.img[:, 640:] = 180
        self.updated = self.img.copy()
        self.updated[240:300, 320:384] = 255  # 局部按钮，约 0.42%
        self.dev = Mock(size=(1280, 720))
        self.dev.grabber = Obj(name="蓝叠窗口截图", _win_grabber=Obj(consecutive_fallbacks=0))
        self.dev.screenshot.return_value = self.img
        self.dev.screenshot_alt.return_value = self.updated
        self.dev.use_alt_capture.return_value = True
        self.r = Runner(self.dev, Mock(), Mock(), Mock(), Mock(), step_mode=False)
        self.r.book.recognize.return_value = Obj(page="dlg_shop", name="商店")
        self.r._react = Mock(return_value=0)
        self.r._fresh_window(self.img)
        self.r._window_since -= 1
        self.r._tap_at = time.monotonic()

    def test_small_lag_uses_adb_until_window_matches(self):
        r = self.r
        r._pre = self.img, r._tap_at + .01
        self.assertIs(r._fresh_window(self.img), self.updated)
        self.assertIsNone(r._pre)
        self.assertFalse(r.alt_at)
        self.dev.use_alt_capture.assert_not_called()
        # 窗口追上了也要复核一次，不因 sample 变化而跳过。
        self.assertIs(r._fresh_window(self.updated.copy()), self.updated)
        self.assertEqual(r.alt_shots, 2)
        self.assertFalse(r._window_recheck)
        self.dev.use_alt_capture.assert_not_called()
        seen = self.updated.copy()
        self.assertIs(r._fresh_window(seen), seen)
        self.assertEqual(r.alt_shots, 2)

    def test_small_lag_that_persists_switches_on_next_look(self):
        self.assertIs(self.r.look().img, self.updated)
        self.dev.screenshot.return_value = self.img.copy()
        self.dev.screenshot.return_value[:12, :12] = 180
        self.assertIs(self.r.look().img, self.updated)
        self.dev.use_alt_capture.assert_called_once_with()
        self.assertFalse(self.r._window_recheck)
        self.assertTrue(self.r.alt_at)

    def test_failed_second_adb_read_stops(self):
        self.r.look()
        self.dev.screenshot_alt.side_effect = TimeoutError()
        with self.assertRaises(Halt):
            self.r.look()

    def test_explicit_verification_skips_grace(self):
        self.assertTrue(self.r.verify_window(self.img))
        self.dev.use_alt_capture.assert_called_once_with()

    def test_alternate_frames_cannot_confirm_window(self):
        r = self.r
        r.look()
        with r._shot_lock:
            self.assertIs(r.look().img, self.updated)
        self.assertTrue(r._window_recheck)
        self.dev.grabber._win_grabber.consecutive_fallbacks = 1
        self.assertIs(r._fresh_window(self.updated), self.updated)
        self.assertTrue(r._window_recheck)
        self.dev.grabber._win_grabber.consecutive_fallbacks = 0
        self.assertIs(r.look().img, self.updated)
        self.dev.use_alt_capture.assert_called_once_with()

    def test_same_page_recheck_cancels_old_tap_and_swipe(self):
        r = self.r
        # 点击前的复核中发现同一页的局部差别，不能继续沿用旧图坐标。
        stale = Seen(self.img, r.book.recognize.return_value, t=time.time() - 1)
        self.assertEqual(r.tap(stale, (10, 20, 30, 40), "购买"), "changed")
        self.assertTrue(r._window_recheck)
        self.dev.screenshot.return_value = self.updated
        self.assertEqual(r.swipe(stale, (100, 480), (100, 300), "商品翻页"), "changed")
        self.assertFalse(r._window_recheck)
        r.human.tap.assert_not_called()
        r.human.swipe.assert_not_called()

    def test_no_action_on_first_discrepant_frame(self):
        r = self.r
        uncertain = r.look()
        self.assertIs(uncertain.img, self.updated)
        self.assertEqual(r.tap(uncertain, (10, 20, 30, 40), "购买"), "changed")
        self.dev.screenshot.return_value = self.updated
        with patch("longniang_pcr.ops.runner.time.time", return_value=uncertain.t + 1):
            self.assertEqual(r.tap(uncertain, (10, 20, 30, 40), "购买"), "changed")
        r.human.tap.assert_not_called()
        self.assertFalse(r._window_recheck)

    def test_quick_retry_only_between_steps_then_regular_backoff(self):
        r = self.r
        self.dev.screenshot_alt.return_value = 255 - self.img
        r.look()
        self.dev.use_alt_capture.assert_called_once_with()
        self.dev.try_window_capture.return_value = "ADB 原始"
        with patch("longniang_pcr.ops.runner.time.time") as clock:
            clock.return_value = r.alt_try + 1.9
            r._restore_capture()
            clock.return_value = r.alt_try + 2
            r.last_page = "battle"
            r._restore_capture()
            r.last_page = "map"
            with r._shot_lock:
                r._restore_capture()
            self.dev.try_window_capture.assert_not_called()
            for attempts, wait in enumerate((30, 60, 120, 120), 1):
                r._restore_capture()
                self.assertEqual(self.dev.try_window_capture.call_count, attempts)
                self.assertEqual(r._retry_window_after, wait)
                clock.return_value += wait
            self.dev.grabber.window_backend = "WGC"
            self.dev.try_window_capture.return_value = "蓝叠窗口截图"
            r._restore_capture()
            self.assertEqual(r.log.event.call_args.kwargs["backend"], "WGC")
            self.assertEqual(r._retry_window_after, 30)
            self.assertFalse(r.alt_at)

    def test_initial_adb_still_waits_thirty_seconds(self):
        self.dev.target.kind = "bluestacks"
        self.dev.grabber.name = "ADB 原始"
        r = Runner(self.dev, Mock(), Mock(), Mock(), Mock(), step_mode=False)
        r.alt_try -= 20
        r._restore_capture()
        self.dev.try_window_capture.assert_not_called()
        self.assertEqual(r._retry_window_after, 30)
