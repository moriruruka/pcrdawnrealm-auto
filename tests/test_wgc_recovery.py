"""只用合成帧和模拟的窗口。不会连接 ADB 或启动桌面捕获。"""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.ops.device import bluestacks as bs, discover, wgc
from longniang_pcr.ops.device.device import Device
from longniang_pcr.ops.runner import CAP_SLOW_MAX, Runner


class AutoWindow(unittest.TestCase):
    def setUp(self):
        self.page = np.zeros((360, 640, 3), np.uint8)
        self.page[:, 320:] = 175
        self.adb = Mock()
        self.adb.screencap_png.return_value = self.page
        self.adb.screencap_raw.return_value = self.page
        self.t = Obj(kind="bluestacks", adb=self.adb, size=(640, 360))
        self.g = discover.Grabber(self.t, None)
        self.g.name, self.g._fn = "ADB 原始", self.adb.screencap_raw
        self.dev = Device(self.t, None, self.g)
        self.primary = bs.BlueStacksWindowGrabber(self.t.size, self.adb.screencap_raw)
        self.primary.hwnd, self.primary.top_hwnd = 10, 11
        self.addCleanup(self.g.close)

    def test_small_stale_button_fails_despite_high_similarity(self):
        ref = self.page.copy()
        ref[20:55, 30:65] = 255
        self.assertGreater(bs._frame_similarity(self.page, ref), .95)
        self.assertLess(np.abs(self.page.astype(float) - ref).mean(), 3)
        self.assertIn("静止", bs.window_difference(self.page, ref, self.page))
        self.assertTrue(bs.window_difference(ref, ref, 255 - ref))

    def test_animation_matched_during_transfer(self):
        # 设备原帧是在传输途中取得的。首尾帧都达不到平均色差阈值。
        start = self.page + 5
        middle = threading.Event()

        def read():
            self.assertTrue(middle.wait(2))
            return self.page

        frames = [start]

        def take():
            if frames:
                return frames.pop()
            if not middle.is_set():
                middle.set()
                return self.page
            return start

        issue, sim = bs._compare_frames(take, read)
        self.assertEqual(issue, "")
        self.assertGreater(sim, .99)

    def test_stale_primary_switch_and_resume_after_wgc(self):
        with (patch.object(bs.sys, "platform", "win32"),
              patch.object(bs, "find_render_window", return_value=(10, 11)),
              patch.object(bs.BlueStacksWindowGrabber, "_capture_once", return_value=255 - self.page),
              patch.object(wgc.WgcGrabber, "_locate", return_value=(10, 11)),
              patch.object(wgc.WgcGrabber, "_capture_once", return_value=self.page)):
            self.assertEqual(self.dev.try_window_capture(), "蓝叠窗口截图")
            self.assertEqual(self.g.window_backend, "WGC")
            win = self.g._win_grabber
            self.assertTrue(self.dev.use_alt_capture())
            self.assertTrue(win._frames.closed)
            self.assertTrue(self.g.name.startswith("ADB"))
            self.assertEqual(self.g.window_backend, "")
        with (patch.object(bs.sys, "platform", "win32"),
              patch.object(bs, "find_render_window", return_value=(10, 11)),
              patch.object(bs.BlueStacksWindowGrabber, "_capture_once", return_value=self.page),
              patch.object(wgc.WgcGrabber, "_locate", side_effect=AssertionError)):
            self.assertEqual(self.dev.try_window_capture(), "蓝叠窗口截图")
            self.assertEqual(self.g.window_backend, "PrintWindow")

    def test_two_stale_sources_keep_working_png(self):
        self.g.name, self.g._fn = "ADB PNG", self.adb.screencap_png
        self.adb.screencap_raw.side_effect = TimeoutError
        with (patch.object(bs.sys, "platform", "win32"),
              patch.object(bs, "find_render_window", return_value=(10, 11)),
              patch.object(bs.BlueStacksWindowGrabber, "_capture_once", return_value=255 - self.page),
              patch.object(wgc.WgcGrabber, "_locate", return_value=(10, 11)),
              patch.object(wgc.WgcGrabber, "_capture_once", return_value=255 - self.page)):
            self.assertEqual(self.dev.try_window_capture(), "ADB PNG")
            self.assertIn("WGC", self.g.window_issue)
            self.assertIs(self.g.grab(), self.page)
            self.assertIs(self.dev.screenshot_alt(), self.page)
        self.adb.screencap_raw.assert_not_called()

    def test_wgc_timeout_is_not_proof_of_recovery(self):
        alt = wgc.WgcGrabber(self.primary)
        with patch.object(alt, "_capture_once", return_value=None):
            with self.assertRaises(RuntimeError):
                bs.confirm_window(alt, self.adb.screencap_raw)
            self.adb.screencap_raw.assert_not_called()
            self.assertIs(alt.grab(), self.page)
            self.assertEqual(alt.consecutive_fallbacks, 2)

    def test_no_other_window_or_monitor_if_multiple_instances(self):
        alt = wgc.WgcGrabber(self.primary)
        players = [{"name": "HD-Player.exe", "pid": p} for p in [125, 126]]
        with (patch.object(bs, "processes", return_value=players),
              patch.object(wgc.win32, "window_pid", return_value=125)):
            with self.assertRaisesRegex(RuntimeError, "唯一"):
                alt._locate()
            self.assertIsNone(alt._capture)

    def test_changed_geometry_or_minimized_rejects_frame(self):
        alt = wgc.WgcGrabber(self.primary)
        alt._control = Mock()
        frame = np.zeros((402, 680, 4), np.uint8)
        frame[40:400, 1:641, :3] = self.page
        box = (680, 402, 1, 40, 640, 360)
        alt._frames.read = Mock(return_value=frame)
        with patch.object(wgc, "_region", side_effect=[box, box, box, (*box[:4], 639, 360), RuntimeError("最小化")]):
            np.testing.assert_array_equal(alt._capture_once(), self.page)
            self.assertIsNone(alt._capture_once())
            self.assertIsNone(alt._capture_once())
        control = alt._control
        alt.close()
        alt.close()
        control.stop.assert_called_once()

    def test_buffer_is_copied_and_outdated_or_unsolicited_frames_are_discarded(self):
        frames = wgc._Frames()
        pic = np.zeros((2, 3, 4), np.uint8)
        frames.arrive(Obj(timespan=25, frame_buffer=pic), None)
        self.assertIsNone(frames.image)
        frames.request = 30
        frames.arrive(Obj(timespan=29, frame_buffer=pic), None)
        self.assertIsNone(frames.image)
        frames.arrive(Obj(timespan=31, frame_buffer=pic), None)
        pic.fill(200)
        self.assertFalse(frames.image.any())
        frames.end()
        self.assertIsNone(frames.read(0))

    def test_slow_prefetch_does_not_stick_on_pending_recheck(self):
        self.g._win_grabber = self.primary
        self.g.name = "蓝叠窗口截图"
        self.primary.consecutive_fallbacks = 2
        r = Runner(self.dev, Mock(), Mock(), Mock(), Mock(), step_mode=False)
        r.pre_slow, r._window_recheck = CAP_SLOW_MAX, True
        self.assertIs(r.look().img, self.page)
        self.assertFalse(r._window_recheck)
        self.assertEqual(r.pre_slow, 0)
        self.assertEqual(r._retry_window_after, 2)
        self.assertTrue(self.g.name.startswith("ADB"))
