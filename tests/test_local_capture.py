"""仅用字节流、模拟窗口和预取缓存验证。"""
from collections import deque
from pathlib import Path
from types import SimpleNamespace as Obj
from contextlib import nullcontext
import os
import struct
import sys
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.ops.device import adb, bluestacks as bs, discover
from longniang_pcr.ops.device.device import Device
from longniang_pcr.ops.runner import Runner


class Socket:
    def __init__(self, data):
        self.remaining = deque(data)
        self.sent = []

    def sendall(self, msg):
        self.sent.append(msg)

    def recv(self, n):
        part = self.remaining.popleft()
        assert len(part) <= n
        return part

    def settimeout(self, timeout):
        assert timeout > 0

    def setsockopt(self, *_):
        pass


class LocalCapture(unittest.TestCase):
    def setUp(self):
        self.adb = adb.Adb("HD-Adb.exe", "127.0.0.1:5555")
        with patch.dict(os.environ, clear=True):
            self.adb.enable_local_capture()
        self.frame = struct.pack("<IIII", 200, 110, 1, 0) + bytes([4, 5, 6, 255]) * (200 * 110)

    def test_fragmented_raw_and_exact_instance(self):
        sock = Socket([b"O", b"KAY", b"OK", b"AY", self.frame[:3], self.frame[3:], b""])
        with patch.object(adb.socket, "create_connection", return_value=nullcontext(sock)) as connect, \
                patch.object(self.adb, "exec_out", side_effect=AssertionError):
            frame = self.adb.screencap_raw()
        self.assertEqual(connect.call_args.args[0], ("127.0.0.1", 5037))
        self.assertEqual([x[4:] for x in sock.sent], [b"host:transport:127.0.0.1:5555", b"exec:screencap"])
        self.assertTrue(all(int(x[:4], 16) == len(x[4:]) for x in sock.sent))
        self.assertEqual(frame.shape, (110, 200, 3))
        self.assertEqual(frame[0, 0].tolist(), [6, 5, 4])

    def test_broken_frame_falls_back_immediately_and_only_once(self):
        cases = [[b""], [b"FAIL"], [b"OKAY", b"FAIL"], [b"OKAY", b"OKAY", self.frame[:-1], b""]]
        for chunks in cases:
            self.adb.local_capture = True
            sock = Socket(chunks)
            with patch.object(adb.socket, "create_connection", return_value=nullcontext(sock)) as opening, \
                    patch.object(self.adb, "exec_out", return_value=self.frame) as cli:
                for _ in range(2):
                    self.assertEqual(self.adb.screencap_raw().shape, (110, 200, 3))
                self.assertFalse(self.adb.local_capture)
                self.assertEqual(opening.call_count, 1)
                self.assertEqual(cli.call_count, 2)
        self.assertEqual(self.adb.local_capture_error, "AdbError")

    def test_timeout_display_and_custom_server(self):
        with patch.object(self.adb, "_local_screencap", side_effect=TimeoutError) as read, \
                patch.object(self.adb, "exec_out", return_value=self.frame) as cli:
            self.adb.screencap_raw(display="1")
            self.assertEqual(cli.call_args.args[0], "screencap -d 1")
            read.assert_not_called()
            self.adb.screencap_raw()
            self.assertFalse(self.adb.local_capture)
        for serial in (None, "", "emulator-5554", "192.0.2.1:5555", "127.0.0.1:5555:other"):
            target = adb.Adb("adb.exe", serial)
            target.enable_local_capture()
            self.assertFalse(target.local_capture)
        for k in ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_PORT", "ANDROID_ADB_SERVER_ADDRESS"):
            with patch.dict(os.environ, {k: "custom"}):
                self.adb.enable_local_capture()
                self.assertFalse(self.adb.local_capture)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_access_denied_reported_and_fallback_preserved(self):
        target = Obj(adb=self.adb, kind="bluestacks", size=(1280, 720))
        g = discover.Grabber(target, None)
        log = Mock()
        with (patch.object(bs, "_dpi_pixels", nullcontext),
              patch.object(bs, "find_render_window", return_value=(11, 12)),
              patch.object(bs.win32, "is_window", return_value=True),
              patch.object(bs.win32, "is_iconic", return_value=False),
              patch.object(bs.win32, "client_area", return_value=(0, 0, 1280, 720)),
              patch.object(bs.BlueStacksWindowGrabber, "_ensure_gdi"),
              patch.object(bs._u32, "PrintWindow", return_value=False),
              patch.object(bs.ctypes, "get_last_error", return_value=5),
              patch.object(self.adb, "_local_screencap", return_value=np.zeros((720, 1280, 3)))):
            self.assertTrue(g.pick(log))
            self.assertEqual(g.name, "ADB 原始（本机直读）")
            self.assertIn("错误 5", g.window_issue)
            self.assertIn("普通权限", log.warn.call_args.args[0])
            self.assertEqual(Device(target, None, g).try_window_capture(), g.name)
            self.assertIn("错误 5", g.window_issue)
            self.assertEqual(g.grab().shape, (720, 1280, 3))

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_invalid_handle_needs_a_new_probe_after_two_adb_frames(self):
        target = Obj(adb=self.adb, kind="bluestacks", size=(1280, 720))
        grabber = discover.Grabber(target, None)
        img = np.zeros((720, 1280, 3), dtype=np.uint8)
        backup = Mock(return_value=img)
        win = bs.BlueStacksWindowGrabber(target.size, backup)
        win.hwnd = 123
        grabber._win_grabber, grabber.name, grabber._fn = win, "蓝叠窗口截图", win.grab
        device = Device(target, None, grabber)
        runner = Runner(device, Mock(), Mock(), Mock(), Mock(), step_mode=False)
        with (patch.object(bs, "_dpi_pixels", nullcontext),
              patch.object(bs, "find_render_window", side_effect=AssertionError),
              patch.object(bs.win32, "is_window", return_value=False)):
            self.assertIs(runner._fresh_window(grabber.grab()), img)
            self.assertEqual(grabber.name, "蓝叠窗口截图")
            self.assertIs(runner._fresh_window(grabber.grab()), img)
            self.assertTrue(grabber.name.startswith("ADB"))
            self.assertIn("失效", grabber.window_issue)
            self.assertEqual(backup.call_count, 2)
            self.assertGreater(runner.alt_try, 0)
            self.assertEqual(grabber._fn, self.adb.screencap_raw)

    def test_swipe_drops_earlier_prefetch(self):
        runner = Runner(Obj(size=(1280, 720)), Mock(), Mock(), Mock(), Mock(), step_mode=False)
        runner.yield_to_hands = Mock(return_value=False)
        runner._react = Mock(return_value=0.0)
        img = np.zeros((720, 1280, 3), dtype=np.uint8)
        seen = Obj(page="map", img=img, t=time.time(), res=Obj(name="地图"))
        runner._pre = img, time.monotonic()
        stamp = runner._pre[1]
        runner.swipe(seen, (960, 320), (320, 320), "看图")
        self.assertIs(runner.log.shot.call_args.args[0], img)
        self.assertEqual(runner.log.event.call_args.kwargs["start"], [960, 320])
        self.assertIsNone(runner._pre)
        self.assertGreaterEqual(runner._tap_at, stamp)
        self.assertEqual(runner._pre_gen, 1)


if __name__ == "__main__":
    unittest.main()
