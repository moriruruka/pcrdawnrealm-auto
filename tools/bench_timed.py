"""离线重建有时间上限的首次编队。关闭模拟结果缓存，测真实选队代码。"""
from __future__ import annotations
import argparse
import collections
import json
import random
import statistics
import time

import psutil
from verify_search import (ROOT, SRC, Log, profiles, Account, config, Judge, Simulator, RunOptions,
                           RunState, Fight)
from bench_history import archive, TYPES
from longniang_pcr.judge import search

MODES = ("standard", "economy", "onnx_dml")
# 与搜索用的种子、固定预算离线样本分开。
TEST = tuple(random.Random(21477).sample(range(10000, 60000), 20))
assert not set(TEST).intersection(search.SEEDS)


class BenchSim(Simulator):
    """避免前一个方法给下一个方法预存模拟结果。"""
    measured = False

    def run(self, *args, **kwargs):
        if self.measured:
            kwargs.update(use_cache=False, store=False)
        return super().run(*args, **kwargs)


def sample(raw, per_layer):
    groups = collections.defaultdict(list)
    errors = []
    for n,x in enumerate(raw):
        kind = TYPES[x["种类"]]
        if (x["认不出的人数"] or x["第几次"] != 1 or x["输过的队"] or x["金币"] is None or
                not x["队伍"] or len(set(x["名单"])) < 7 or len(set(x["队伍"][0])) != 5 or
                not set(x["队伍"][0]) <= set(x["名单"]) or not all(type(r) == int for r in x["遗物"])):
            continue
        if (kind == "normal") != (x["关卡"] is None):
            continue
        if not x["结果"]:
            errors.append(n)
        elif kind != "boss":
            groups[kind,x["层"]].append(n)
    rng = random.Random(28171)
    picked = []
    for (kind,layer), group in sorted(groups.items()):
        size = min(len(group),per_layer*(1 if kind == "normal" else 2))
        picked.extend(rng.sample(group, size))
    rng.shuffle(picked)
    return errors + picked


def cpu_time(proc):
    t=proc.cpu_times()
    return t.user + t.system


def evaluate(j, proc, i, ix, x, *, details=False):
    kind = TYPES[x["种类"]]
    # 公会参与「稳分」的决策条件。缺少这一项会把咲恋的常规组误测成旧策略。
    s=RunState(guild=x.get("公会", ""), area=x["层"], roster=x["名单"], relics=x["遗物"],
               fight=Fight(kind=kind, quest=x["关卡"]))
    s.hud.coins=x["金币"]
    sit = j.situation(s)
    qids, generic = j._fight_quests(s)
    sim=j.sim
    # 首领只走一遍，快速选队在代码中不参与首领分支。
    methods = MODES[i%3:]+MODES[:i%3] if kind!="boss" else ("standard",)
    picks = {"logged":tuple(sorted(x["队伍"][0]))}
    scores = {"logged":{}}
    for mode in methods:
        j.search_mode=mode
        j.evs.clear()
        calls_before=sum(r["kind"]=="onnx_candidates" for r in j.log.items)
        before=sim.sent
        sim.measured=True
        start=cpu_time(proc)
        t=time.perf_counter()
        ans=j.team(s,single=(kind=="boss"))
        elapsed=time.perf_counter()-t
        cpu=cpu_time(proc)-start
        sim.measured=False
        if not ans.teams:
            raise RuntimeError(f"{ix} {mode} 编队失败 {ans.reason}")
        pick = tuple(sorted(ans.teams[0]))
        assert len(set(pick))==5 and set(pick)<=set(sit.roster)
        picks[mode]=pick
        calls=sum(r["kind"]=="onnx_candidates" for r in j.log.items)-calls_before
        assert calls == int(mode=="onnx_dml" and kind=="extreme"), (ix,mode,kind,calls)
        sent=sim.sent-before
        assert 0 < sent <= j.max_sims, (mode,sent)
        scores[mode]=dict(wall=round(elapsed,3), sim_cpu=round(cpu,3), sent=sent, nn_calls=calls, method=ans.method,
                          pred=ans.predicted, effective=mode!="standard" and "复核" in ans.method)
    tests = [(q,TEST[n%len(TEST)]) for n,q in enumerate(qids)] if generic else [(qids[0],z) for z in TEST]
    unique = list(dict.fromkeys(picks.values()))
    results = sim.run([sit.battle(q, team, seed) for team in unique for q,seed in tests],
                      j.account, boss_hp=kind=="boss", use_cache=False, store=False)
    if len(results)!=len(unique)*len(tests) or not all(v and v.ok for v in results):
        raise ValueError(f"{ix} 无效的保留样本")
    for mode,team in picks.items():
        k=unique.index(team)*len(tests)
        outcomes=results[k:k+len(tests)]
        scores[mode].update(wins=sum(y.won for y in outcomes),seconds=round(sum(y.seconds for y in outcomes if y.won),3))
        if details:
            scores[mode].update(team=list(team), holdout=[round(y.seconds, 3) if y.won else None for y in outcomes])
    return dict(index=ix,kind=kind,qid=x["关卡"],layer=x["层"],lost=not x["结果"],
                overconfident=not x["结果"] and x["预计"].get("赢") is True,
                count=len(tests),scores=scores)


def stats(rows):
    out={}
    groups=collections.defaultdict(list)
    for r in rows:
        groups[r["kind"]+("_loss" if r["lost"] else "_win")].append(r)
    for name,group in groups.items():
        by=out[name]={}
        for mode in group[0]["scores"]:
            sm=[r["scores"][mode] for r in group]
            w=sum(s["wins"] for s in sm)
            report=dict(cases=len(sm),tests=sum(x["count"] for x in group),wins=w,
                        win_secs=round(sum(x["seconds"] for x in sm)/w,2) if w else None)
            if mode!="logged":
                for k in ("wall","sim_cpu","sent"):
                    report["avg_"+k]=round(statistics.mean(x[k] for x in sm),3)
                report["short"]=sum(x["effective"] for x in sm)
                report["full_seeds"]=sum(x["pred"].get("验证数")==5 for x in sm)
                report["max_wall"]=max(x["wall"] for x in sm)
            by[mode]=report
    return out


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--per-layer",type=int,default=2)
    a=ap.parse_args()
    assert a.per_layer>=0
    if (ROOT/"state/sim_server.json").exists() or (ROOT/"state/desktop.lock").exists():
        raise RuntimeError("请先关闭桌面程序")
    out=ROOT/".build/bench"
    out.mkdir(exist_ok=True,parents=True)
    raw=archive()
    picks=sample(raw,a.per_layer)
    cfg=config.load()
    cfg["root"]=str(SRC)
    opts=RunOptions(perf="中",think=3,boss_think=20,search_mode="onnx_dml",prior_mode="public")
    cfg["judge"].update(seconds=opts.judge_seconds(),background=False,perf_level=opts.perf,
                        search_mode=opts.search_mode,prior_mode=opts.prior_mode)
    account=Account.load(profiles.active_path(SRC))
    sim=BenchSim(cfg,cache_path=out/"timed.sqlite")
    j=None
    print("重建",len(picks),"组局面，失利",sum(not raw[n]["结果"] for n in picks),flush=True)
    try:
        if not sim.start() or not sim.status.owner:
            raise RuntimeError(sim.status.reason or "需要独立的模拟进程")
        if not sim.warm_up(account,5) or sim.warm_failed:
            raise RuntimeError("热身未通过")
        log=Log()
        proc=psutil.Process(sim.status.pid)
        j=Judge(sim,account,cfg,log)
        j.start()
        if not j.candidates.ready.wait(30) or not j.candidates.status.get("ready"):
            raise RuntimeError(j.candidates.status)
        rows=[]
        pack=dict(engine=sim.status.version,cn=sim.status.cn_version,backend=j.candidates.status,per_layer=a.per_layer,
                  mode=opts.perf,think=opts.think,boss=opts.boss_think,cache=False,rows=rows,sent_counter="post")
        for i,ix in enumerate(picks):
            r=evaluate(j,proc,i,ix,raw[ix])
            rows.append(r)
            pack["summary"]=stats(rows)
            pack["requests"]=[x for x in log.items if x["kind"]=="onnx_candidates"]
            tmp=out/"timed.new"
            tmp.write_text(json.dumps(pack,ensure_ascii=False,indent=1),"utf8")
            tmp.replace(out/"timed.json")
            print(f"{i+1}/{len(picks)} {ix} {r['kind']}",[(m,x["wins"],x.get("wall")) for m,x in r["scores"].items()],flush=True)
        print(json.dumps(pack["summary"],ensure_ascii=False),flush=True)
    finally:
        if j:
            j.close()
        sim.close()


if __name__=="__main__":
    main()
