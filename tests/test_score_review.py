"""得分选项、旧版摘要和效率对照。"""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ui import runlog
import score_review as review

SUMMARY = """
第 1 趟 咲恋救济院：撤退（区域 2：绕不开商店）；5 格，赢 普通 2，输 0 场；3 分钟
第 2 趟 咲恋救济院：打通了；31 格，赢 普通 6、极难 7、首领 2（地图普通 6、极难 6），输 0 场；得分 51,200；25 分钟
第 3 趟 咲恋救济院：没到分，撤退重打；30 格，赢 普通 6、极难 6、首领 1，输 0 场；估分 50,800；18 分钟
第 4 趟 咲恋救济院：打通了；31 格，赢 普通 6、极难 6、首领 2，输 0 场；估分 51,600；23 分钟
第 5 趟 咲恋救济院：没票停下；0 格，赢 没打赢过，输 0 场；0 分钟
"""


class Review(unittest.TestCase):
    def setUp(self):
        self.run = dict(
            started=datetime(2026, 12, 28, 12).timestamp(),
            ended=datetime(2026, 12, 28, 14).timestamp(),
            key="maze",
            code=0,
            text=SUMMARY,
        )

    def test_defaults_legacy_and_command_roundtrip(self):
        for mode in ("steady", "record", "original"):
            o = RunOptions(
                score_mode=mode, settle=51000, peak_score=53000, spend=True, perf="中", think=3, boss_think=20
            )
            parsed, rest = RunOptions.from_args(o.to_args())
            self.assertEqual(rest, [])
            self.assertEqual(parsed.to_dict(), o.to_dict())
            self.assertEqual(parsed.settle, 51000)
        for prefs in ({}, {"score_mode": "wrong"}, {"score_mode": None}):
            self.assertEqual(RunOptions.from_dict(prefs).score_mode, "original")

    def test_old_and_interrupted_tasks_consume_time(self):
        task = review.parse(self.run)
        self.assertEqual(task.policy, "旧记录")
        self.assertEqual(task.attempts, 4)
        other = review.parse(dict(self.run, text="", code=1))
        all_tasks = review.aggregate([task, other])
        self.assertEqual(all_tasks["hours"], 4)
        self.assertEqual(all_tasks["interrupted"], 1)
        self.assertEqual(all_tasks["wasted"], 21)
        self.assertEqual(all_tasks["reached"], 3)
        self.assertEqual(all_tasks["paid_mean"], 51400)
        self.assertEqual(all_tasks["hit"], 2)
        self.assertEqual(all_tasks["rate"], 0.5)
        confirmed = review.aggregate([task], confirmed=True)
        self.assertEqual(confirmed["hit"], 1)
        self.assertEqual(confirmed["paid_mean"], 51200)
        self.assertEqual(confirmed["best"], 51600)
        self.assertEqual(review.aggregate([task], 53000)["hit"], 0)
        self.assertIsNone(review.aggregate([])["rate"])

    def test_new_run_persistence_and_broken_record(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = dict(
                self.run, score_settings=dict(score_mode="record", settle=51000, peak_score=53000, spend=True)
            )
            saved = runlog.save_run(root, record)
            self.assertTrue(saved.is_file())
            saved.with_name("bad.json").write_text("[", "utf8")
            saved.with_name("other.json").write_text(json.dumps(dict(self.run, key="profile")), "utf8")
            loaded, n = review.load(root)
            self.assertEqual(n, 1)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].policy, "冲榜 53000 · 51000")
            self.assertEqual(len(review.rows(loaded, 51000)), 2)
            self.assertIsNone(review.parse(dict(record, ended=-2)))
            self.assertIsNone(review.parse(dict(record, started=float("nan"))))

    def test_shelf_abort_is_not_mixed_with_final_or_entry_limits(self):
        text = ("第 11 趟 咲恋救济院：撤退（末店第 1 批货已复核。按进店本金重新选购，后续遗物全按最低价，"
                "最高 50,800 分，低于 51,000，退出商店后撤退重开）；30 格；22 分钟")
        task = review.parse(dict(self.run, text=text))
        self.assertEqual(task.retreats, [("第五层货架复核", 22)])
        self.assertEqual(task.early, 1)
        self.assertFalse(task.final or task.paid)

    def test_retreat_costs_and_threshold_groups(self):
        task = review.parse(self.run)
        more = review.parse(
            dict(
                self.run,
                text="""第 1 趟 咲恋救济院：撤退（第五层分数复核，余额不足）；26 格；15 分钟
第 2 趟 咲恋救济院：撤退（首领战失败）；17 格；11 分钟
第 3 趟 咲恋救济院：撤退（其他）；2 格；缺少耗时""",
            )
        )
        items = review.costs([task, more])
        self.assertEqual(items[0], ("终点未达结算线", 1, 1, 18, "38.3%"))
        self.assertEqual(items[1][0], "第五层商店上限")
        self.assertEqual(items[2][0], "首领失利")
        self.assertEqual(items[3][0], "第 2 层路线")
        self.assertIsNone(items[4][3])
        self.assertEqual(review.costs([]), [])
        self.assertIn(("51,200", 2, "66.7%", 2, 1.0), review.bands([task], 51200))
        self.assertIn(("51,200", 2, "66.7%", 1, 0.5), review.bands([task], 51200, True))
        self.assertIsNone(review.bands([], 51000)[0][2])

    def test_before_after_and_time_windows(self):
        new = review.parse(self.run)
        prior = review.parse(
            dict(self.run, started=self.run["started"] - 86400, ended=self.run["ended"] - 86400)
        )

        def row(when, game, wall, won=True):
            return {"时间": when.isoformat(), "种类": "普通战斗", "结果": won, "游戏秒": game, "现实秒": wall}

        battles = [
            row(new.when, 7, 8),
            row(prior.when, 7, 14),
            row(new.when, 90, 100, False),
            row(new.when + timedelta(hours=4), 88, 92),
            {},
            {"种类": "极难战斗", "时间": "---", "结果": True},
        ]
        self.assertEqual(review.period_times([new], battles), [("普通战斗", 1, 7, 8)])
        summary = review.contrast([new, prior], [new], battles, 51000, False)
        self.assertIn("7.0 / 8.0", summary)
        self.assertIn("7.0 / 14.0", summary)
        self.assertIn("此前 1 次任务", summary)


if __name__ == "__main__":
    unittest.main()
