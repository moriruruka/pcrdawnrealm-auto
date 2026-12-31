"""桌面菜单、个人资料、缓存及战绩。只在临时目录写测试文件。"""
from pathlib import Path
import os
import sys
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT/"src"
sys.path[:0]=[str(ROOT/"app"),str(SRC),str(SRC/"tools"),str(ROOT/"tools")]
from longniang_pcr.account import profiles
from longniang_pcr.sim.cache import ResultCache
from longniang_pcr.maze.options import RunOptions
import battle_review
import desktop_cpu
import replay
import server


class DesktopCases(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.folder=Path(t.name)
        self.runtime = self.folder / "state"
        env = patch.dict(os.environ, LNPCR_RUNTIME=str(self.runtime))
        env.start()
        self.addCleanup(env.stop)

    def portable(self):
        """用空的解释器文件测试打包版路径选择，不启动它或读取已安装程序的用户目录。"""
        self.worker = self.folder / "runtime/python.exe"
        self.worker.parent.mkdir()
        self.worker.touch()
        scripts = self.folder / "src/tools"
        scripts.mkdir(parents=True)
        for name in ("train_personal.py", "maze.py", "scan.py"):
            self.assertTrue((SRC / "tools" / name).is_file(), name)
            (scripts / name).touch()
        with patch.object(sys, "path", sys.path.copy()):
            return server.App(self.folder, desktop=True)

    def test_maze_start_reminds_about_animations_without_changing_settlement(self):
        from desktop import maze_start_message
        for spend in (False, True):
            with self.subTest(spend=spend):
                message = maze_start_message("刷分 × 1 局", "稳分", "51,000 分", spend)
                for item in ("刷分 × 1 局", "稳分", "51,000 分", "迷宫首页", "角色加入动画",
                             "技能动画", "连结爆发动画", "UB", "下一场战斗起生效"):
                    self.assertIn(item, message)
                self.assertEqual("消耗通行证" in message, spend)
                self.assertEqual("不结算" in message, not spend)

    def test_cpu_tracks_share_of_machine_without_blocking(self):
        meter = desktop_cpu.CpuMeter()
        samples = [(100., 50., (42, 10.), 1.), (116., 58., (42, 10.), 4.2)]
        with patch.object(desktop_cpu, 'read_times', side_effect=samples) as read, \
                patch.object(desktop_cpu.time, 'monotonic', side_effect=[1., 1.5, 2.]):
            self.assertTrue(meter.sample(42))
            self.assertIsNone(meter.system)
            self.assertFalse(meter.sample(42))
            self.assertTrue(meter.sample(42))
            self.assertEqual(read.call_count, 2)
            self.assertEqual(meter.system, 50.)
            self.assertAlmostEqual(meter.simulation, 20.)
            self.assertIn("战斗模拟 20.0%", meter.text())

    def test_cpu_meter_ignores_new_process_and_missing_samples(self):
        meter = desktop_cpu.CpuMeter()
        samples = [(10., 4., (1, 1.), 0.), (20., 10., (1, 2.), 1.),
                   (30., 12., None, None), OSError("disconnected"), (50., 21., (2, 3.), 5.)]
        with patch.object(desktop_cpu, 'read_times', side_effect=samples), \
                patch.object(desktop_cpu.time, 'monotonic', side_effect=[1., 2., 2.1, 3.1, 4.1]):
            for pid in (1, 1, None, None, 2):
                self.assertTrue(meter.sample(pid))
                self.assertIsNone(meter.simulation)
            self.assertIsNone(meter.system)
        self.assertIsNone(desktop_cpu.percent(-1, 10))
        self.assertIsNone(desktop_cpu.percent(1, 0))

    def test_store_spending_uses_one_purchase_per_event(self):
        lap=replay.Lap(self.folder, [
            {"kind": "hud","moves":0,"coins":2000},
            *[{"kind":"survey_done","area":i} for i in range(1,6)],
            {"kind":"shop_buy","item":["relic",1,"guard",None,1170],"n":1},
            {"kind":"shop_buy","item":["relic",2,"guard",None,1820],"n":2},
            {"kind":"shop_refresh","cost":300,"n":1},
            {"kind":"final_score","score":51000,"coins":95}])
        self.assertEqual(replay.coin_flow(lap),(2000,2990,300,95))
        lap.events[0]["moves"]=2
        self.assertIsNone(replay.coin_flow(lap))
        lap.events[0]["moves"]=0
        lap.events.pop()
        self.assertIsNone(replay.coin_flow(lap))

    def test_cache_limit_reuses_freed_pages(self):
        cache=ResultCache(self.folder/"results.sqlite")
        try:
            cache.MAX_BYTES=1
            cache.TRIM_EVERY=3
            for n in range(3):
                cache.put_many({str(k):{"result":0} for k in range(n*3,(n+1)*3)})
            self.assertEqual(cache.count(),3)
            self.assertEqual(set(cache.get_many(["0","1","6","7","8"])),{"6","7","8"})
        finally:
            cache.close()

    def test_review_handles_interrupted_write(self):
        f=self.folder/"b.jsonl"
        record=dict(种类="极难战斗",预计={"赢":True,"胜率":1.0},结果=False)
        new=dict(种类="普通战斗",预计={"赢":True,"胜率":1.0,"验证数":5,"搜索模式":"standard"},结果=True)
        f.write_text(json.dumps(record)+"\n"+json.dumps(new)+"\n{","utf8")
        rows,skip=battle_review.load(f)
        self.assertEqual(skip,1)
        self.assertEqual(battle_review.summary(rows)[:2],(2,1))
        self.assertEqual(battle_review.summary(rows,"legacy")[3],1)
        self.assertEqual(battle_review.summary(rows,"standard")[:2],(1,0))
        self.assertEqual(battle_review.summary(rows,limit=1)[:2],(1,0))

    def test_front_end_uses_local_worker_and_no_web_port(self):
        app=self.portable()
        try:
            self.assertIsNone(app.httpd)
            self.assertEqual(Path(app.launcher.python), self.worker)
            self.assertFalse(app.launcher.running())
            self.assertIn("personal",[x["key"] for x in app.menu()["scan"]])
            self.assertFalse(app.prefs({"maze":{}})[0])
            self.assertEqual(app.launcher.prefs_path.resolve(), (self.runtime / "gui_prefs.json").resolve())
        finally:
            app.close()

    def test_prefs_do_not_lose_other_fields(self):
        app=self.portable()
        try:
            p=app.launcher.prefs_path=self.folder/"p.json"
            old=RunOptions(spend=True,settle=51200,prior_mode="personal",search_mode="economy",resume=True)
            app.launcher.save_prefs(old)
            self.assertFalse(app.prefs({"maze":{"queue":[]}})[0])
            self.assertTrue(app.prefs({"maze":{"think":7}})[0])
            m=json.loads(p.read_text("utf8"))["maze"]
            self.assertEqual(m["settle"],51200)
            self.assertEqual(m["think"],7)
            self.assertEqual(m["prior_mode"],"personal")
            self.assertEqual(m["search_mode"],"economy")
            self.assertNotIn("resume",m)
            self.assertTrue(p.with_name("p.json.bak").is_file())
            with patch.object(app.launcher,"save_prefs",side_effect=OSError("只读")):
                self.assertFalse(app.prefs({"maze":{"think":11}})[0])
        finally:
            app.close()

    def stats_app(self):
        app=server.App.__new__(server.App)
        app.src=self.folder
        app.launcher=Mock()
        app.launcher.state.return_value={"running":False}
        return app

    def stats_data(self):
        return {"kind":server.STATS_KIND,"format":1,
                "guilds":{"runs":{"公会":[dict(t="2026-12-05",score=51400,minutes=21.,result="cleared")]}},
                "runs":[dict(key="maze",started=1797422244.,ended=1797422250.,title="测试",code=0,head="",text="")]}

    def test_stats_merge_and_replace_managed_logs_only(self):
        app=self.stats_app()
        d=self.stats_data()
        d["guilds"]["runs"]["公会"]*=2
        d["runs"]*=2
        self.assertTrue(app.stats_import({"data":d})[0])
        self.assertTrue(app.stats_import({"data":d})[0])
        self.assertEqual(len(app._guild_book()["公会"]),1)
        path,runs=app._stat_files()
        self.assertEqual(len(list(runs.glob("*.json"))),1)
        (runs/"20261228-221421_manual.note.json").write_text("{}")
        d["runs"]=[]
        d["guilds"]["runs"]["公会"]=[dict(t="2026-12-06",score=None,minutes=None,result="stopped")]
        self.assertTrue(app.stats_import({"mode":"replace","data":d})[0])
        self.assertEqual(len(list(runs.glob("*.json"))),1)
        self.assertEqual(app._guild_book(),d["guilds"]["runs"])
        self.assertTrue(list((self.folder/"logs/stat-backups").glob("*/runs/*maze.json")))

    def test_stats_invalid_or_unbacked_import_keeps_records(self):
        app=self.stats_app()
        d=self.stats_data()
        self.assertTrue(app.stats_import({"data":d})[0])
        original=app._stat_files()[0].read_bytes()
        d["runs"][0]["started"]=float("inf")
        d["guilds"]["runs"]["公会"][0]["score"]=51300
        self.assertFalse(app.stats_import({"mode":"replace","data":d})[0])
        with patch.object(app,"_stat_backup",return_value=""):
            self.assertFalse(app.stats_reset({})[0])
        self.assertEqual(app._stat_files()[0].read_bytes(),original)
        app.launcher.state.return_value={"running":True}
        self.assertFalse(app.stats_reset({})[0])

    def test_stats_write_error_restores_old_records(self):
        from longniang_pcr.sim import snapshots
        app=self.stats_app()
        d=self.stats_data()
        self.assertTrue(app.stats_import({"data":d})[0])
        original=app._stat_files()[0].read_bytes()
        d["guilds"]["runs"]["公会"][0]["score"]=51300
        d["runs"][0]["started"]-=500
        write=snapshots.atomic_write
        def reject_run(path,body):
            if path.name.endswith("_maze.json"):
                raise OSError("写入中断")
            return write(path,body)
        with patch.object(snapshots,"atomic_write",side_effect=reject_run):
            self.assertFalse(app.stats_import({"data":d})[0])
        self.assertEqual(app._stat_files()[0].read_bytes(),original)
        self.assertEqual(len(list(app._stat_files()[1].glob("*.json"))),1)

    def test_account_switch_does_not_touch_game(self):
        root=self.folder
        (root/"data").mkdir()
        a=profiles.load(root)
        first=a.path()
        a.add("另一份")
        a.save()
        self.assertNotEqual(profiles.active_path(root),first)
        self.assertEqual(profiles.active(root).name,"另一份")

    def test_explicit_emulator_does_not_cross_brands(self):
        from longniang_pcr.ops.device import discover as d
        with patch.object(d.mumu,"find_installs",return_value=([],{})) as mm, \
             patch.object(d,"_find_bluestacks_target",return_value=None) as bs:
            with patch.dict(d.os.environ,LNPCR_EMULATOR="bluestacks"):
                with self.assertRaisesRegex(d.DiscoverError,"蓝叠"):
                    d.find_target(Mock())
                mm.assert_not_called()
            bs.reset_mock()
            with patch.dict(d.os.environ,LNPCR_EMULATOR="mumu"):
                with self.assertRaisesRegex(d.DiscoverError,"MuMu"):
                    d.find_target(Mock())
                bs.assert_not_called()

    def test_idle_mumu_allows_running_bluestacks(self):
        from longniang_pcr.ops.device import discover as d
        report,target=Mock(),Mock()
        probe=dict(raw=[],running=[],infos={0:{}})
        with patch.dict(d.os.environ,LNPCR_EMULATOR="auto"), \
             patch.object(d.mumu,"find_installs",return_value=([Mock()],{})), \
             patch.object(d,"_probe",return_value=probe), \
             patch.object(d,"_find_bluestacks_target",return_value=target):
            self.assertIs(d.find_target(report),target)

    def test_emulator_preference_keeps_maze_options(self):
        app=self.portable()
        try:
            la=app.launcher
            la.prefs_path=self.folder/"opts.json"
            la.save_prefs(RunOptions(think=8))
            self.assertTrue(la.select_emulator("bluestacks")[0])
            self.assertEqual(la.load_prefs()["maze"]["think"],8)
            self.assertFalse(la.select_emulator("typo")[0])
            la.save_prefs(RunOptions(think=4))
            self.assertEqual(la.emulator(),"bluestacks")
            with patch.object(la,"running",return_value=True):
                self.assertFalse(la.select_emulator("mumu")[0])

        finally:
            app.close()

    def test_desktop_commands_include_all_search_options(self):
        app=self.portable()
        try:
            FT=app.G.FT
            opts=RunOptions(search_mode="onnx_dml",prior_mode="mixed",retry_policy="always",think=4)
            v=FT.command(FT.MAZE,opts,app.launcher.python,SRC)
            self.assertEqual(Path(v[0]), self.worker)
            self.assertEqual(Path(v[1]),SRC/"tools/maze.py")
            parsed,rest=RunOptions.from_args(v[2:])
            self.assertEqual(parsed,opts)
            self.assertEqual(rest,[])
        finally:
            app.close()
