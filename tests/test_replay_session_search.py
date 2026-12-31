"""实战归档、过滤和配对计算的离线测试，不启动游戏或模拟服务。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
with patch.dict(os.environ):
    import replay_session_search as replay


class SessionTest(unittest.TestCase):
    def setUp(self):
        team = [[1, 2, 3, 4, 5]]
        self.row = {"局": 1, "公会": "咲恋", "种类": "极难战斗", "关卡": 55, "队伍": team,
                    "结果": False, "现实秒": 10.2, "第几次": 1, "认不出的人数": 0,
                    "输过的队": [], "金币": 0, "遗物": [7, 19], "名单": list(range(1, 8))}
        info = dict(battle="extreme", quest=55, teams=team, attempt=1)
        self.plan = dict(kind="team_plan", borrowed=0, unknown=0, **info)
        self.events = [dict(kind="lap", trip=1, guild="咲恋", options=dict(resume=False)),
                       self.plan, dict(kind="battle_end", seconds=10.2, result="lose", **info),
                       dict(kind="lap_end")]

    def test_keep_first_loss(self):
        pack = replay.session_data([self.events], [self.row], {}, "digest")
        self.assertEqual(pack["plans"], [self.plan])
        self.assertEqual(replay.reason(self.row, self.plan), "")

    def test_mismatched_and_incomplete(self):
        cases = [([self.events[:-1]], [self.row]), ([self.events], []),
                 ([self.events], [self.row, self.row]), ([self.events], [dict(self.row, 现实秒=10.3)]),
                 ([self.events], [dict(self.row, 结果=True)]),
                 ([self.events, self.events], [self.row, self.row])]
        for laps, battles in cases:
            with self.assertRaises(ValueError):
                replay.session_data(laps, battles, {}, "digest")

    def test_exclusions(self):
        for changes in (dict(种类="首领战"), dict(金币=None), dict(遗物=["未知"]),
                        dict(第几次=2), dict(认不出的人数=1), dict(队伍=[[1, 1, 2, 3, 4]]),
                        dict(名单=list(range(6))), dict(关卡=None)):
            self.assertTrue(replay.reason(dict(self.row, **changes), self.plan))
        for changes in (dict(borrowed=1), dict(unknown=1), dict(quest=99)):
            self.assertTrue(replay.reason(self.row, dict(self.plan, **changes)))

    def test_paired(self):
        standard = dict(team=[1], wall=3.1, holdout=[10, None, 20, 11, None])
        other = dict(team=[2], wall=1.1, holdout=[8, 20, None, 10, None])
        row = dict(kind="extreme", scores=dict(standard=standard, economy=standard, onnx_dml=other))
        p = replay.compare([row])["extreme"]
        self.assertEqual(p["standard_to_economy"]["same_team"], 1)
        self.assertEqual(p["standard_to_onnx_dml"],
                         dict(same_team=0, win_to_loss=1, loss_to_win=1, both_won=2,
                              game_change=-1.5, total_wall_change=-2.0))
        other["holdout"].pop()
        with self.assertRaises(ValueError):
            replay.compare([row])

    def test_block_if_live_or_recent(self):
        with TemporaryDirectory() as tmp, patch.object(replay, "SRC", Path(tmp)):
            with patch.object(replay.ActiveMaze, "current", return_value=object()):
                with self.assertRaises(RuntimeError):
                    replay.idle()
            replay.idle()
            logfile = Path(tmp) / "logs/laps/001_maze/events.jsonl"
            logfile.parent.mkdir(parents=True)
            logfile.touch()
            with self.assertRaises(RuntimeError):
                replay.idle()
            os.utime(logfile, (0, 0))
            replay.idle()
