"""启动回退、窗口截图复核和预取争用。只使用模拟帧。"""
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.ops.device import bluestacks as bs, discover
from longniang_pcr.ops.device.device import Device
from longniang_pcr.ops.runner import Runner


class CaptureRecovery(unittest.TestCase):
    def setUp(self):
        self.target = Obj(kind="bluestacks", adb=Mock(), size=(1280, 720))
        self.g = discover.Grabber(self.target, None)
        self.g.name = "ADB 原始"
        self.g._fn = self.target.adb.screencap_raw
        self.dev = Device(self.target, None, self.g)
        self.image = np.full((300, 480, 3), 210, np.uint8)
        self.image[:100] = 32

    def runner(self):
        return Runner(self.dev, Mock(), Mock(), Mock(), Mock(), step_mode=False)

    def test_initial_adb_retry_only_for_bluestacks(self):
        self.assertTrue(self.runner().alt_at)
        self.g.name = "蓝叠窗口截图"
        self.assertFalse(self.runner().alt_at)
        self.g.name = "ADB PNG"
        self.target.kind = "mumu"
        self.assertFalse(self.runner().alt_at)

    def test_no_retry_in_fight_or_while_prefetching(self):
        r = self.runner()
        self.dev.try_window_capture = Mock(return_value="蓝叠窗口截图")
        r._restore_capture()
        r.alt_try -= 31
        r.last_page = "battle"
        r._restore_capture()
        r.last_page = "map"
        with r._shot_lock:
            r._restore_capture()
        self.dev.try_window_capture.assert_not_called()
        r._pre = (self.image, 1)
        r._restore_capture()
        self.assertIsNone(r._pre)
        self.assertFalse(r.alt_at)
        r._restore_capture()
        self.dev.try_window_capture.assert_called_once_with()

    def test_backoff_and_invalid_reference(self):
        r = self.runner()
        with patch.object(bs, "BlueStacksWindowGrabber") as wg:
            wg.return_value.probe.return_value = False
            for expected in (60, 120, 120):
                r.alt_try -= 125
                r._restore_capture()
                self.assertEqual(r._retry_window_after, expected)
                self.assertEqual(self.g.name, "ADB 原始")
            self.assertEqual(wg.return_value.close.call_count, 3)
            self.target.adb.screencap_raw.assert_not_called()
            self.assertIs(self.g._fn, self.target.adb.screencap_raw)

    def test_mismatch_after_probe_keeps_device_capture(self):
        self.target.adb.screencap_raw.return_value = self.image
        with patch.object(bs, "BlueStacksWindowGrabber") as wg:
            wg.return_value.probe.return_value = True
            wg.return_value.grab.return_value = 255 - self.image
            self.assertTrue(self.dev.try_window_capture().startswith("ADB"))
            self.assertIs(self.g._fn, self.target.adb.screencap_raw)
            wg.return_value.grab.return_value = self.image
            self.assertEqual(self.dev.try_window_capture(), "蓝叠窗口截图")

    def test_window_requires_valid_and_matching_device_image(self):
        wg = bs.BlueStacksWindowGrabber((480, 300), lambda: None)
        with (patch.object(bs.sys, "platform", "win32"), patch.object(bs, "_dpi_pixels", nullcontext),
              patch.object(bs, "find_render_window", return_value=(1, 2)),
              patch.object(wg, "_capture_once", return_value=self.image)):
            for bad in (None, np.zeros((20, 20, 3)), self.image[:, :, 0], 255 - self.image):
                self.assertFalse(wg.probe(bad))
            self.assertTrue(wg.probe(self.image.copy()))
