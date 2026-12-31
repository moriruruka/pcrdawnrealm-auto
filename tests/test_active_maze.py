"""桌面工具与后台任务的日志、停止和重复启动保护。使用临时目录，不连接游戏。"""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path[:0] = [str(SRC), str(SRC / "tools"), str(SRC.parent / "app")]

import psutil
import server
from longniang_pcr.ui.active_maze import ActiveMaze, Monitor


class ActiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "src"
        self.job = ActiveMaze(3779, time.time() - 120, "20261230-130000_maze.txt", "stop_998_123456.flag", "刷分 × 2 局")
        self.output = self.src / "logs" / "输出" / self.job.log
        self.output.parent.mkdir(parents=True)
        self.output.write_text("第一层\n", encoding="utf-8")
        self.job.publish(self.src)
        fake = patch("longniang_pcr.ui.active_maze.psutil.Process")
        self.addCleanup(fake.stop)
        self.lookup = fake.start()
        self.proc = self.lookup.return_value
        self.proc.create_time.return_value = self.job.started
        self.proc.ppid.return_value = 998
        self.worker = self.src / "tools" / "maze.py"
        self.proc.cmdline.return_value = ["python", str(self.worker), "--spend"]
        self.monitor = Monitor(self.src)

    def observe(self, running=False):
        state = dict(running=running, lines=[])
        self.monitor.poll(state, self.root)
        return state

    def test_incremental_with_partial_utf8_and_local_cursor(self):
        first = self.observe()
        self.assertEqual(first["queue"], self.job.queue)
        self.assertEqual(first["doing"], "第一层")
        self.assertGreaterEqual(first["seconds"], 120)
        self.assertEqual(self.observe()["lines"], [])
        data = "第二层\n".encode()
        with self.output.open("ab") as f:
            f.write(data[:2])
        self.assertEqual(self.observe()["lines"], [])
        with self.output.open("ab") as f:
            f.write(data[2:])
        self.assertEqual(self.observe()["lines"], ["第二层"])
        self.assertFalse(self.observe()["stop_asked"])
        self.assertTrue(self.monitor.stop(self.root)[0])
        self.assertTrue(self.observe()["stop_asked"])
        self.assertEqual((self.root / self.job.stop).read_text(), "stop")
        self.assertEqual(self.observe(running=True)["lines"], [])

    def test_cannot_stop_another_job(self):
        self.observe()
        other = replace(self.job, pid=5555, stop="stop_998_2345.flag")
        other.publish(self.src)
        self.job.finish(self.src)
        self.assertEqual(ActiveMaze.current(self.src), other)
        self.assertFalse(self.monitor.stop(self.root)[0])
        self.assertFalse((self.root / other.stop).exists())

    def test_stale_reused_process_or_foreign_path_is_ignored(self):
        for job in (replace(self.job, started=self.job.started-10), replace(self.job, stop="../stop.flag"),
                    replace(self.job, log="../foreign.txt"), replace(self.job, started=float("nan"))):
            with self.subTest(job=job):
                job.publish(self.src)
                self.assertFalse(self.observe()["running"])
        self.job.publish(self.src)
        self.proc.cmdline.return_value = ["python", str(self.root / "old" / "tools" / "maze.py")]
        self.assertFalse(self.observe()["running"])
        self.lookup.side_effect = psutil.NoSuchProcess(self.job.pid)
        self.assertFalse(self.observe()["running"])

    def test_last_lines_on_worker_exit_and_no_restart(self):
        self.observe()
        with self.output.open("a", encoding="utf-8") as f:
            f.write("正常结束\n")
        self.job.finish(self.src)
        state = self.observe()
        self.assertEqual(state["lines"], ["正常结束"])
        self.assertFalse(state["running"])
        self.assertFalse(self.monitor.stop(self.root)[0])
        self.assertEqual(self.observe()["lines"], [])

    def test_desktop_stream_supplements_local_lines_and_blocks_second_start(self):
        app = server.App(self.root, desktop=True)
        try:
            app.launcher.note("本地日志")
            state = app.state(0)
            self.assertTrue(state["external"])
            self.assertIn("本地日志", state["lines"])
            self.assertIn("第一层", state["lines"])
            self.assertEqual(app.state(state["next"])["lines"], [])
            with patch.object(app.G.FT, "all_features", return_value={"maze":app.G.FT.MAZE}):
                ok, note = app.run({"key":"maze"})
            self.assertFalse(ok)
            self.assertIn("后台迷宫任务", note)
        finally:
            app.close()
