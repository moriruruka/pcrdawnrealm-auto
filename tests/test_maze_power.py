"""蓝叠迷宫的临时电源请求，不实际改变测试机状态。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops import afk


class MazePower(unittest.TestCase):
    def test_existing_preferences_and_uncheck_round_trip(self):
        options = RunOptions.from_dict({"no_ticket_stop": True, "settle": 51000, "score_mode": "steady"})
        self.assertTrue(options.keep_display)
        self.assertNotIn("--keep_display", options.to_args())
        options.keep_display = False
        args = options.to_args()
        self.assertIn("--no-keep_display", args)
        self.assertEqual(RunOptions.from_args(args), (options, []))
        self.assertFalse(RunOptions.from_dict(options.to_dict(remembered_only=True)).keep_display)
        self.assertEqual(RunOptions.from_args(["--no-settle"])[1], ["--no-settle"])

    def test_display_only_for_bluestacks_and_restored(self):
        for emulator, enabled, flags in (("bluestacks", True, 3), ("bluestacks", False, 1), ("mumu", True, 1)):
            with self.subTest(emulator=emulator, enabled=enabled):
                with patch.object(afk, "_execution_state", return_value=0x80000000) as state:
                    with afk.maze_power(emulator, True, enabled, Mock()):
                        state.assert_called_once_with(0x80000000 | flags)
                    self.assertEqual(state.call_args_list[-1], call(0x80000000))

    def test_stop_and_error_restore_preexisting_request(self):
        for error in (RuntimeError, KeyboardInterrupt):
            with patch.object(afk, "_execution_state", return_value=0x80000001) as state:
                with self.assertRaises(error):
                    with afk.maze_power("bluestacks", True, True, Mock()):
                        raise error
                self.assertEqual(state.call_args_list, [call(0x80000003), call(0x80000001)])

    def test_display_denied_keeps_system_request(self):
        with patch.object(afk, "_execution_state", side_effect=[0, 0x80000000, 0x80000001]) as state:
            log = Mock()
            with afk.maze_power("bluestacks", True, True, log):
                log.event.assert_called_once_with("maze_power", display_requested=True, display_active=False,
                                                  system_active=True)
            self.assertEqual(state.call_args_list, [call(0x80000003), call(0x80000001), call(0x80000000)])

    def test_no_new_request_if_disabled(self):
        with patch.object(afk, "_execution_state") as state:
            with afk.maze_power("bluestacks", False, False, Mock()):
                pass
            state.assert_not_called()
