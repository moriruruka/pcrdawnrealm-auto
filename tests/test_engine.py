"""不连接游戏。用假设备、假请求及本地识别表回归桌面版的关键逻辑。"""
from __future__ import annotations
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path[:0] = [str(SRC),str(SRC/"tools"),str(ROOT/"tools")]
from longniang_pcr.ops.runner import Halt, Runner
from longniang_pcr.ops.faces import FaceBook, encode
from longniang_pcr.judge import personal, onet, preview, search
from longniang_pcr.judge.judge import Judge, JudgeDown
from longniang_pcr.maze import battle, team, eyes, event, map as maze
from longniang_pcr.maze.state import RunState, INSIDE, Fight
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.sim.request import Outcome
from longniang_pcr.sim.gamedata import GameData


class Capture(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((720,1280,3),np.uint8)
        self.image[:,640:] = 170
        self.other = self.image.copy()
        self.other[440:565,190:305]=255
        self.r = r = Runner.__new__(Runner)
        r.dev = Mock()
        r.dev.grabber.name="蓝叠窗口截图"
        r.dev.screenshot_alt.return_value=self.other
        r.dev.use_alt_capture.return_value=True
        r.log=Mock()
        r._window_frame=b""
        r._tap_at=r.alt_shots=r._pre_gen=0
        r._pre_lock=threading.Lock()
        r._pre=(self.image,1000)
        self.tick = 5
        p=patch("longniang_pcr.ops.runner.time.monotonic",side_effect=lambda:self.tick)
        p.start()
        self.addCleanup(p.stop)
        self.assertIs(r._fresh_window(self.image),self.image)

    def test_stale_frame_by_tap(self):
        self.r._tap_at=5.1
        self.tick=5.5
        self.assertIs(self.r._fresh_window(self.image),self.image)
        self.r.dev.screenshot_alt.assert_not_called()
        self.tick=6.05
        self.assertIs(self.r._fresh_window(self.image),self.other)
        self.r.dev.use_alt_capture.assert_called_once()
        self.assertEqual(self.r.alt_shots,1)
        self.assertIsNone(self.r._pre)
        self.assertEqual(self.r._pre_gen,1)

    def test_same_static_page(self):
        self.tick=12
        self.r.dev.screenshot_alt.return_value=self.image
        self.r._fresh_window(self.image)
        self.r.dev.use_alt_capture.assert_not_called()
        self.assertEqual(self.r.alt_shots,1)

    def test_new_frames_not_interrupted(self):
        self.tick=10
        self.r._tap_at=5.3
        self.r._fresh_window(self.other)
        self.r.dev.screenshot_alt.assert_not_called()

    def test_black_or_mismatched_frame_stops(self):
        for alt in (np.zeros_like(self.image),self.other[10:]):
            self.tick+=10
            self.r.dev.screenshot_alt.return_value=alt
            with self.assertRaises(Halt):
                self.r._fresh_window(self.image)

    def test_failed_probe_stops(self):
        self.tick=11
        self.r.dev.screenshot_alt.side_effect=TimeoutError()
        with self.assertRaisesRegex(Halt,"停止"):
            self.r._fresh_window(self.image)

    def test_other_capture_backends_unchanged(self):
        self.tick=12
        self.r.dev.grabber.name="MuMu 接口"
        self.r._fresh_window(self.image)
        self.r.dev.screenshot_alt.assert_not_called()


class Safety(unittest.TestCase):
    def setUp(self):
        self.s=s=RunState(stage=INSIDE,area=5)
        self.o=o=RunOptions(spend=True,settle=51000)
        self.ctx=NS(state=s,opts=o,log=Mock(),services={},cfg={"maze":{"gate_area4":8000}},r=Mock())
        self.seen=NS(img=None,page="ready")

    def test_resume_missing_score_stops(self):
        self.s.history_unseen=True
        result=maze._final_gate(self.ctx,self.seen)
        self.assertTrue(result.hold)
        self.assertFalse(self.s.retreat)
        self.assertEqual(self.s.settled,"hold")

    def test_incomplete_hud_stops(self):
        self.assertTrue(maze._final_gate(self.ctx,self.seen).hold)
        self.assertFalse(self.s.retreat)

    def test_zero_threshold_allows_explicit_spending(self):
        self.o.settle = 0
        self.assertIsNone(maze._final_gate(self.ctx,self.seen))
        self.assertEqual(self.s.settled,"fight")

    def test_no_pass_spending_stops(self):
        self.o.spend=False
        self.o.settle=0
        self.s.final_score=99999
        self.assertTrue(maze._final_gate(self.ctx,self.seen).hold)
        self.assertEqual(self.s.settled,"hold")

    def test_threshold_equality(self):
        self.s.final_score=51000
        maze._final_gate(self.ctx,self.seen)
        self.assertEqual(self.s.settled,"fight")

    def test_below_threshold(self):
        self.s.final_score=50999
        maze._final_gate(self.ctx,self.seen)
        self.assertTrue(self.s.restart and self.s.retreat)

    def test_boss_ready_cannot_skip_confirmation(self):
        self.s.fight=Fight(kind="boss")
        self.s.fight.enemy_read=True
        with self.assertRaisesRegex(Halt,"结算条件"):
            battle.on_ready(self.ctx,self.seen)
        self.ctx.r.tap.assert_not_called()

    def test_boss_tab_guard(self):
        self.s.fight=Fight(kind="normal")
        self.ctx.eyes=Mock()
        self.ctx.eyes.team.return_value=NS(boss_tab=2)
        with self.assertRaisesRegex(Halt,"结算条件"):
            team.on_team(self.ctx,self.seen)
        self.ctx.r.tap.assert_not_called()

    def test_gate_only_when_enabled(self):
        self.s.area=4
        route=NS(value=7000,kinds=[])
        for early,want,hist in [("off",51000,False),("observe",51000,False),("on",0,False),("on",51000,True)]:
            self.o.abort_early,self.o.settle,self.s.history_unseen=early,want,hist
            maze._gate_layout(self.ctx,route)
            self.assertFalse(self.s.retreat)
        self.s.history_unseen=False
        maze._gate_layout(self.ctx,route)
        self.assertTrue(self.s.retreat and self.s.aborted)


class Inference(unittest.TestCase):
    def test_options_round_trip(self):
        for mode in ("standard","economy","onnx_cpu","onnx_dml"):
            for prior in ("mixed","personal","public"):
                o=RunOptions(search_mode=mode,prior_mode=prior,retry_policy="always",resume=True,spend=True)
                actual,rest=RunOptions.from_args(o.to_args())
                self.assertFalse(rest)
                self.assertEqual(actual,o)
                self.assertNotIn("resume",actual.to_dict(True))
                self.assertEqual(actual.to_dict(True)["prior_mode"],prior)
        self.assertEqual(RunOptions.from_dict({"search_mode":"typo"}).search_mode,"standard")

    def test_fast_win_requires_real_validation(self):
        pred={"赢":True,"胜率":1.0,"用时秒":40,"验证数":5}
        f=NS(predicted=pred,attempt=0,lost=[],kind="extreme")
        self.assertTrue(Judge.fast_win(f))
        for field,value in [("kind","boss"),("attempt",1),("lost",[[1,2,3,4,5]])]:
            self.assertFalse(Judge.fast_win(NS(**{**vars(f),field:value})))
        for field,val in [("验证数",1),("验证数",None),("全关复核",False),("胜率",.8),("用时秒",40.1),("赢",False),("用时秒","？")]:
            f.predicted={**pred,field:val}
            self.assertFalse(Judge.fast_win(f))

    def test_mid_session_version_guard(self):
        j=Judge.__new__(Judge)
        j.sim=NS(status=NS(data_versions=["a","b"],cn_version="v1",program="p"),ready=True)
        j._started_version=j._version()
        j.sim.status.data_versions.reverse()
        j._check_version()
        j.sim.status.cn_version="v2"
        with self.assertRaisesRegex(JudgeDown,"变化"):
            j._check_version()

    def test_trial_bypasses_partial_or_risky_results(self):
        for n,p,seconds,valid in [(1,1.,20,False),(5,.8,20,False),(5,1.,38,False),(5,1.,20,True)]:
            x=search.Score((1,2,3,4,5),runs=n,seeds=n,win=p,seconds=seconds)
            with patch.object(onet,"quick_one",return_value=(Mock(),[x])):
                selected=preview.trial(None,[1],list(range(1,14)),{},[],123)
            self.assertEqual(selected is not None,valid)

    def test_complete_win_preferred_to_faster_unverified_win(self):
        a,b=(1,2,3,4,5),(1,2,3,4,6)
        e=Mock()
        e.score.side_effect=lambda t,*_:search.Score(t,runs=5 if t==a else 1,seeds=5 if t==a else 1,win=1.,seconds=20 if t==a else 5)
        sh=onet.Shooter(e,[1],onet.Budget(deadline=1.0))
        with patch.object(sh,"ranked",return_value=[(b,2),(a,1)]):
            self.assertEqual(sh.finals()[0].team,a)
        e.run.assert_not_called()

    def test_preview_simulates_and_verifies(self):
        sim=Mock(spec=["run"])
        sim.run.side_effect=lambda bs,*a,**kw:[Outcome(True,result=0,damage=1000,frames=600,seed=b.seed) for b in bs]
        s=search.Situation.of(range(1,21),[],1000,5)
        e=search.Evaluator(sim,{},s,{1:search.QuestInfo(1,False,1000)})
        score=preview.trial(e,[1],s.roster,{},[],41,ranked=[(1,2,3,4,5)])
        self.assertEqual(score.win,1)
        self.assertEqual(score.seeds,5)
        self.assertLessEqual(len(e.memo),64)

    def test_time_and_cap_reserved_for_final_checks(self):
        import time
        sim=Mock(spec=["run","cap_left"])
        left=[20]
        def run(bs,*args,**kw):
            left[0]-=len(bs)
            return [Outcome(True,result=0,damage=1000,frames=600,seed=b.seed) for b in bs]
        sim.run.side_effect=run
        sim.cap_left.side_effect=lambda:left[0]
        s=search.Situation.of(range(1,21),[],1000,5)
        e=search.Evaluator(sim,{},s,{1:search.QuestInfo(1,False,1000)})
        b=onet.Budget(deadline=time.time()+3)
        sh,fin=onet.quick_one(e,[1],s.roster,5,b,{},finals=2,hold_sims=8,reserve=.2)
        self.assertIs(sh.budget,b)
        self.assertEqual(b.teams,12)
        self.assertEqual(left[0],0)
        self.assertEqual([sc.seeds for sc in fin],[5,5])

    def test_small_budget_is_respected(self):
        sim=Mock(spec=["run"])
        sim.run.side_effect=lambda bs,*a,**kw:[Outcome(True,result=0,damage=1000,frames=600,seed=b.seed) for b in bs]
        s=search.Situation.of(range(1,21),[],1000,5)
        e=search.Evaluator(sim,{},s,{1:search.QuestInfo(1,False,1000)})
        onet.quick_one(e,[1],s.roster,5,onet.Budget(max_teams=1),{},finals=0)
        self.assertEqual(len(e.memo),1)

    def test_balanced_personal_groups(self):
        ids=list(range(1,310))
        rows=list(personal.groups(ids,1))
        self.assertEqual(len(rows),372)
        self.assertEqual(rows,list(personal.groups(ids,1)))
        for group in range(6):
            g=rows[group*62:group*62+62]
            self.assertEqual(set(ids),{x for t,seed in g for x in t})
            self.assertTrue(all(len(set(t))==5 for t,seed in g))

    def test_private_score_identity_and_integrity(self):
        ids=set(range(1,7))
        gd=NS(npc=ids,units=ids,quests_for=lambda *a:[NS(id=1)])
        sim=NS(gamedata=gd,status=NS(program="A",data_versions=["a","b"]),account_fp=lambda a:a.fp)
        account=NS(units=ids,fp="fp")
        with tempfile.TemporaryDirectory() as tmp:
            key=personal.identity(sim,account,5)
            p=personal.path_for(tmp,key)
            z={"1":{str(uid):.1 for uid in ids}}
            personal._save(p,dict(identity=key,z=z))
            sim.status.data_versions.reverse()
            self.assertIn(1,personal.read(tmp,sim,account,5))
            account.fp="other"
            self.assertFalse(personal.read(tmp,sim,account,5))
            account.fp="fp"
            self.assertFalse(personal.read(tmp,sim,account,4))
            z["1"].pop("6")
            personal._save(p,dict(identity=key,z=z))
            self.assertFalse(personal.read(tmp,sim,account,5))
            self.assertFalse((Path(tmp)/"data/train").exists())

    def test_personal_training_no_public_dependencies(self):
        sim=Mock()
        sim.status=NS(program="A",data_versions=["A"])
        sim.account_fp.return_value="account1"
        ids=set(range(1,16))
        q=NS(id=1,kind="extreme",enemies=[NS(hp=500)])
        sim.gamedata=NS(units=ids,npc=ids,quests_for=lambda *a:[q],quests={1:q})
        sim.run.side_effect=lambda bs,*a,**kw:[Outcome(True,result=0,damage=500,frames=200+sum(b.team),seed=b.seed) for b in bs]
        with tempfile.TemporaryDirectory() as tmp:
            acc=NS(units=ids)
            stop=Mock()
            dst=personal.train(tmp,sim,acc,5,stop,lambda t:None)
            self.assertTrue(dst.exists())
            self.assertEqual(len(personal.read(tmp,sim,acc,5)[1]),15)
            self.assertFalse((Path(tmp)/"data/train").exists())
            self.assertFalse(dst.with_suffix(".partial").exists())

    def test_fishing_ocr_when_template_missing(self):
        e=eyes.Eyes.__new__(eyes.Eyes)
        e.book=Mock(marks={},classify=Mock(return_value=(None,0,False)))
        with patch.object(eyes.ocr,"available",return_value=True),patch.object(eyes.ocr,"read_box",return_value="选择钓鱼地点"):
            self.assertEqual(e.event(np.zeros((720,1280,3),np.uint8)),"fishing")
        self.assertIn("fishing",event.EVENT_OPTIONS)

    def test_face_updates_keep_learned_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            fp=encode(np.ones((16,17,3),np.float32)/30)
            base=Path(folder)/"base.json"
            local=Path(folder)/"local.json"
            initial=dict(seen=[fp],role="seed")
            base.write_text(json.dumps(dict(faces={1:initial,2:initial})),"utf8")
            local.write_text(json.dumps(dict(faces={1:dict(seen=[fp],role="learned")})),"utf8")
            book=FaceBook(local,seed=base)
            self.assertEqual(set(book.faces),{1,2})
            self.assertEqual(book.faces[1]["role"],"learned")
            self.assertFalse(book.dirty)


if __name__=="__main__":
    unittest.main()
