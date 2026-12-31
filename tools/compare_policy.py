"""受控的离线单队对照。需另备 LimingjieNN 源码与 R3 发布模型，命令行显式指定。"""
import argparse
import json
import os
from pathlib import Path
import random
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
os.environ["LNPCR_RUNTIME"] = str(ROOT / "state")
os.environ["OPENBLAS_NUM_THREADS"] = "1"
from longniang_pcr import config
from longniang_pcr.account import profiles
from longniang_pcr.account.store import Account
from longniang_pcr.judge import personal, search, onet
from longniang_pcr.judge.judge import _stable
from longniang_pcr.judge.prior import Priors
from longniang_pcr.ops import perf
from longniang_pcr.sim.simulator import Simulator

import numpy as np
import onnxruntime as ort

from longniang_pcr.judge.nn_model import Towers


def bench(sim, acc, model, count, outdir, repeats):
    gd = sim.gamedata
    search.set_objective("speed")
    prior = Priors.load(SRC, gd, 5, acc)
    local = personal.read(SRC, sim, acc, 5)
    assert local, "请先生成账号评分"
    units = sorted(set(model.c.units) & set(acc.units) & set(gd.npc))
    assert len(units) >= 20
    quests = personal.targets(gd, 5)
    rng = random.Random(261229)
    rng.shuffle(quests)
    rows = []
    pack = dict(model=model.golden, engine=sim.status.version, cn=gd.version, units=len(units), rows=rows)
    def save():
        (outdir/"comparison.json").write_text(json.dumps(pack, indent=1, ensure_ascii=False), "utf8")

    for i, qid in enumerate(quests[:count] * repeats):
        q = gd.quests[qid]
        rng = random.Random(982451653 + i)
        # Synthetic, version-independent samples. No access to game or account login.
        roster = sorted(rng.sample(units, rng.choice([20, 24, 28])))
        relics = sorted(rng.sample(sorted(set(model.c.relics) & set(gd.relics)), rng.choice([6, 12, 18])))
        sit = search.Situation.of(roster, relics, rng.randint(400, 9000), 5)
        info = search.QuestInfo(qid, q.kind == "boss", sum(e.hp for e in q.enemies))
        def ev():
            return search.Evaluator(sim, acc, sit, {qid: info}, chunk=96)
        public = prior.unit(qid)
        personal_z = local[qid]
        mixed = {u: .7 * public.get(u, 0) + .3 * personal_z.get(u, 0) for u in roster}
        openings = prior.openings(qid, roster, 5)[:16]
        chosen = {}
        cost = {}
        def quick(name, z, seeds, n, finals):
            e = ev()
            _, fin = onet.quick_one(e, [qid], roster, 5, onet.Budget(max_teams=n), z,
                                    rng_seed=_stable((qid,), sit.roster, sit.relics), openings=seeds, finals=finals)
            assert fin and fin[0].runs > 0
            chosen[name] = fin[0].team
            cost[name] = len(e.memo)
        t0 = time.perf_counter()
        order, ms = model.rank(sit, qid, rng)
        end_ms = (time.perf_counter()-t0)*1000
        chosen["onnx"] = order[0]
        cost["onnx"] = 0
        e = ev()
        sh = onet.Shooter(e, [qid], onet.Budget(max_teams=16))
        sh.shoot(order[:16])
        chosen["rerank"] = sh.finals(4)[0].team
        cost["rerank"] = len(e.memo)
        quick("public", public, openings, 96, 6)
        quick("personal", personal_z, [], 96, 6)
        quick("mixed", mixed, openings, 96, 6)
        quick("hybrid", public, order[:24] + openings, 48, 4)
        # Evaluation seeds are not used for fitting or selecting any team.
        cases = list(dict.fromkeys(chosen.values()))
        seeds = (2117, 3331, 4849, 7771, 9511)
        results = sim.run([sit.battle(qid, t, seed) for t in cases for seed in seeds], acc,
                          boss_hp=info.boss, use_cache=False, store=False)
        assert all(r and r.ok for r in results) and len(results) == 5 * len(cases)
        by_team = {t: results[j*5:j*5+5] for j,t in enumerate(cases)}
        metrics = {}
        for k,t in chosen.items():
            outcomes = by_team[t]
            metrics[k] = dict(wins=sum(o.won for o in outcomes), time_sum=round(sum(o.seconds for o in outcomes if o.won), 3),
                              sims=cost[k], value=round(sum(search.value(o, info) for o in outcomes)/5, 6))
        rows.append(dict(i=i, qid=qid, kind=q.kind, area=q.area, roster=len(roster), relics=len(relics),
                         tower_b_ms=round(ms, 2), total_ms=round(end_ms, 2), metrics=metrics))
        print(i+1, qid, q.kind, {n:x["wins"] for n,x in metrics.items()}, flush=True)
        save()
    summary = {}
    for method in rows[0]["metrics"]:
        stats = [row["metrics"][method] for row in rows]
        wins = sum(x["wins"] for x in stats)
        summary[method] = dict(wins=wins, evaluated=len(rows)*5, seconds=round(sum(x["time_sum"] for x in stats)/max(wins, 1),2),
                               avg_sims=round(statistics.mean(x["sims"] for x in stats),1))
    pack["summary"] = summary
    save()
    print(summary)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--nn", type=Path, required=True, help="可信的 LimingjieNN 源码目录（只用于离线对照）")
    parser.add_argument("--count", type=int, default=60)
    parser.add_argument("--repeats", type=int, default=2)
    a = parser.parse_args()
    model = Towers(a.nn)
    print("模型验证", model.golden, flush=True)
    if a.count <= 0:
        return
    out = ROOT / ".build/bench"
    out.mkdir(exist_ok=True, parents=True)
    acc = Account.load(profiles.active_path(SRC))
    sim = Simulator(config.load(), cache_path=out / "bench.sqlite")
    if sim.state_file.exists():
        raise RuntimeError("请先关闭桌面窗口，避免和实际任务并发")
    gate = None
    try:
        if not sim.start():
            raise RuntimeError(sim.status.reason)
        gate = perf.Gate(sim.status.pid)
        if not gate.set_rate(.25):
            perf.apply(sim.status.pid, "低")
        assert sim.warm_up(acc, 5) and not sim.warm_failed
        bench(sim, acc, model, a.count, out, a.repeats)
    finally:
        if gate:
            gate.close()
        sim.close()


if __name__ == "__main__":
    main()
