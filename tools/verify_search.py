"""直接走桌面任务的 Judge.team。只重建局面，不连接游戏或模拟器。"""
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0,str(SRC))
os.environ["LNPCR_RUNTIME"] = str(ROOT/"state")
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"

from longniang_pcr import config
from longniang_pcr.account import profiles
from longniang_pcr.account.store import Account
from longniang_pcr.maze.state import Fight,RunState
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.judge.judge import Judge
from longniang_pcr.sim.simulator import Simulator


class Log:
    def __init__(self):
        self.items=[]
    def event(self, kind, **data):
        if kind in ("gate","prior_source","onnx_candidates","gate_close"):
            self.items.append(dict(kind=kind,**data))
    def say(self, s):
        print(s,flush=True)


def check(sim, acc):
    archive=[json.loads(x) for x in (SRC/"logs/battles.jsonl").read_text("utf-8-sig").splitlines() if x.strip()]
    model=json.loads(next((ROOT/"vendor/LimingjieNN/models").glob("*/feature_pack.json")).read_text("utf8"))
    rows=[]
    def pick(name, area, known=True, supported=True):
        for x in reversed(archive):
            if (x["种类"]==name and x["层"]==area and bool(x["关卡"])==known and len(x["名单"])>=7
                    and not x["认不出的人数"] and x["金币"] is not None and x["第几次"]==1
                    and all(type(r) is int for r in x["遗物"])
                    and (not supported or all(str(u) in model["units"] for u in x["名单"]))):
                return x
        raise RuntimeError("无匹配的历史样本")
    for mode,prior in [("standard","public"),("economy","personal"),("onnx_cpu","mixed"),("onnx_dml","public")]:
        opts=RunOptions(perf="中",think=3,boss_think=5,search_mode=mode,prior_mode=prior)
        cfg=config.load()
        cfg["root"]=str(SRC)
        cfg["judge"].update(seconds=opts.judge_seconds(),background=False,perf_level=opts.perf,search_mode=mode,prior_mode=prior)
        log=Log()
        j=Judge(sim,acc,cfg,log)
        row=dict(mode=mode,prior=prior,results=[],events=log.items)
        try:
            j.start()
            if j.candidates:
                if not j.candidates.ready.wait(25) or not j.candidates.status.get("ready"):
                    raise RuntimeError(j.candidates.status)
                row["backend"]=j.candidates.status
            probes=[("extreme",pick("极难战斗",3)),("normal",pick("普通战斗",2,False))]
            if mode=="onnx_dml":
                probes.append(("boss",pick("首领战",3)))
            for k,x in probes:
                s=RunState(area=x["层"],roster=x["名单"],relics=x["遗物"],fight=Fight(kind=k,quest=x["关卡"]))
                s.hud.coins=x["金币"]
                t0=time.monotonic()
                ans=j.team(s,single=(k=="boss"))
                elapsed=round(time.monotonic()-t0,2)
                assert ans.teams and all(len(set(t))==len(t)==5 and set(t)<=set(s.roster) for t in ans.teams)
                assert ans.predicted.get("验证数") and ans.sims>0, ans
                entry=dict(kind=k,method=ans.method,sims=ans.sims,elapsed=elapsed,prediction=ans.predicted)
                row["results"].append(entry)
                print(mode,prior,entry,flush=True)
            if j.candidates:
                events=[e for e in log.items if e["kind"]=="onnx_candidates"]
                assert len(events)==1 and events[0]["count"]>0,events
        finally:
            j.close()
        rows.append(row)
    (ROOT/".build/qa/search.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),"utf8")


def main():
    if (ROOT/"state/sim_server.json").exists():
        raise RuntimeError("请先关闭桌面工具和其他测试")
    out=ROOT/".build/qa"
    out.mkdir(parents=True,exist_ok=True)
    acc=Account.load(profiles.active_path(SRC))
    sim=Simulator(config.load(),cache_path=out/"judge.sqlite")
    try:
        if not sim.start() or not sim.status.owner:
            raise RuntimeError(sim.status.reason)
        if not sim.warm_up(acc,5) or sim.warm_failed:
            raise RuntimeError("热身未通过")
        check(sim,acc)
    finally:
        sim.close()


if __name__=="__main__":
    main()
