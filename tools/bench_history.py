"""用本地实战记录的名单、金币和遗物做离线对照。不会连接游戏。"""
from __future__ import annotations
import argparse
import collections
import json
from pathlib import Path
import random
import statistics
import time

from compare_policy import SRC, ROOT, Towers, Account, profiles, perf, config, Simulator, search, personal, Priors, onet, _stable
from longniang_pcr.judge import preview
from longniang_pcr.judge.judge import Judge

KEEP_SEEDS = (2971, 3163, 4793, 6571, 7331)
TYPES = {"首领战": "boss", "普通战斗": "normal", "极难战斗": "extreme"}


def archive():
    rows = []
    for ln in (SRC / "logs" / "battles.jsonl").read_text("utf-8-sig").splitlines():
        if ln.strip():
            rows.append(json.loads(ln))
    return rows


def history_stats(rows):
    from types import SimpleNamespace
    # 旧日志没有独立记录实际复验次数。此处只回放它报告的胜率、时长和首战条件。
    # 旧日志没有验证次数，单列按已有字段筛出的候选和有完整证据的行数。
    fast = [x for x in rows if Judge.fast_candidate(SimpleNamespace(kind=TYPES[x["种类"]], predicted=x["预计"] or {},
                                                              lost=x["输过的队"], attempt=x["第几次"] - 1))]
    return dict(first=rows[0]["时间"], last=rows[-1]["时间"], total=len(rows),
                by_kind=dict(collections.Counter(TYPES[x["种类"]] for x in rows)), losses=sum(not x["结果"] for x in rows),
                fast=len(fast), fast_lost=sum(not x["结果"] for x in fast),
                verified_fast=sum(x["预计"].get("验证数")==len(search.SEEDS) for x in fast),
                fast_by_kind=dict(collections.Counter(TYPES[x["种类"]] for x in fast)),
                unexpected_boss_loss=sum(x["种类"] == "首领战" and not x["结果"] and (x["预计"] or {}).get("胜率")==1 for x in rows))


def sample(rows, model, gd, scale):
    grouped = collections.defaultdict(list)
    for i,x in enumerate(rows):
        k, q, team = TYPES[x["种类"]], x["关卡"], x["队伍"]
        if not (x["第几次"] == 1 and not x["输过的队"] and x["金币"] is not None and not x["认不出的人数"]
                and team and len(team[0]) == len(set(team[0])) == 5 and len(set(x["名单"])) >= 7
                and set(team[0]) <= set(x["名单"]) <= set(model.c.units) & set(gd.units)
                and set(x["遗物"]) <= set(model.c.relics) & set(gd.relics)):
            continue
        if k == "normal" or (q in model.c.quests and q in gd.quests and gd.quests[q].kind == k):
            grouped[k, x["层"]].append((i,x))
    rng = random.Random(844273)
    sample_ = []
    for (kind, area), group in sorted(grouped.items()):
        n = min(len(group), scale * {"normal": 2, "extreme": 6, "boss": 4}[kind])
        sample_.extend(rng.sample(group, n))
    rng.shuffle(sample_)
    return sample_, {k+str(a):len(v) for (k,a),v in grouped.items()}


def evaluate(sim, account, model, judge, pz, ix, x):
    gd = sim.gamedata
    kind = TYPES[x["种类"]]
    generic = kind == "normal"
    qid = x["关卡"]
    allq = [q.id for q in gd.quests_for(kind, x["层"], 5)] if generic else [qid]
    qs = judge._hardest(allq, 6)
    sit = search.Situation.of(x["名单"], x["遗物"], x["金币"], 5)
    seed = _stable(tuple(qs), sit.roster, sit.relics)
    public = judge._prior(qs)
    local = {u: statistics.mean(pz[judge.priors.key(q)].get(u, -1) for q in qs) for u in sit.roster}
    blended = {u: .7 * public.get(u,0.) + .3 * local[u] for u in sit.roster}
    openings = judge._openings(sit, qs, 5)
    methods = {"logged": (tuple(sorted(x["队伍"][0])), None, False)}
    if not generic:
        order, _ = model.rank(sit, qid, random.Random(seed))
        methods["onnx"] = (order[0], 0, False)
    else:
        order = []
    def compute(name, z, starts, use_preview=False, ranked=()):
        e = search.Evaluator(sim, account, sit, judge._quest_info(qs), chunk=96)
        score = None
        if use_preview:
            score = preview.trial(e, qs, sit.roster, z, starts, seed, ranked=ranked, generic=generic)
        used = score is not None
        if not used:
            _, f = onet.quick_one(e, qs, sit.roster, 5, onet.Budget(max_teams=96), z,
                                  openings=starts, rng_seed=seed, finals=6)
            if not f:
                raise ValueError("选择没有返回有效结果")
            score = f[0]
        methods[name] = (score.team, len(e.memo), used)
    compute("public", public, openings)
    compute("short", public, openings, True)
    if not generic:
        compute("personal", local, [])
        compute("mixed", blended, openings)
        compute("screen", public, openings, True, order)
    # 普通战斗原日志无法确定真实关卡，逐个覆盖该层的所有关卡，每关 1 个独立种子。
    tests = [(q,KEEP_SEEDS[j % len(KEEP_SEEDS)]) for j,q in enumerate(allq)] if generic else [(qid,s) for s in KEEP_SEEDS]
    teams = list(dict.fromkeys(t for t,_,_ in methods.values()))
    ys = sim.run([sit.battle(q, t, s) for t in teams for q,s in tests], account,
                 boss_hp=kind=="boss", use_cache=False, store=False)
    if len(ys)!=len(teams)*len(tests) or not all(y and y.ok for y in ys):
        raise ValueError(f"第 {ix} 条记录存在无效模拟")
    result = {}
    for name,(team,cost,early) in methods.items():
        j = teams.index(team) * len(tests)
        vals = ys[j:j+len(tests)]
        result[name] = dict(wins=sum(v.won for v in vals), seconds=round(sum(v.seconds for v in vals if v.won),3),
                            sims=cost, early=early)
    return dict(index=ix, kind=kind, area=x["层"], qid=qid, roster=len(sit.roster), count=len(tests), scores=result)


def stats(rows):
    out = {}
    for k in ("normal","extreme","boss"):
        group = [r for r in rows if r["kind"]==k]
        if not group:
            continue
        by = out[k] = {}
        for method in group[0]["scores"]:
            scores=[r["scores"][method] for r in group]
            win=sum(x["wins"] for x in scores)
            by[method]=dict(cases=len(group), n=sum(x["count"] for x in group), wins=win,
                            win_seconds=round(sum(x["seconds"] for x in scores)/max(1,win),2),
                            avg_sims=round(statistics.mean(x["sims"] for x in scores),2) if method!="logged" else None,
                            early=sum(x["early"] for x in scores))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nn", type=Path)
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()
    raw = archive()
    hist = history_stats(raw)
    print(hist, flush=True)
    if a.stats:
        return
    if not a.nn or a.scale < 1:
        ap.error("需要 --nn 目录及正整数 scale")
    if (ROOT / "state" / "sim_server.json").exists():
        raise RuntimeError("请先关闭桌面工具和其他测试")
    m = Towers(a.nn)
    out = ROOT / ".build" / "bench"
    out.mkdir(exist_ok=True, parents=True)
    account = Account.load(profiles.active_path(SRC))
    sim = Simulator(config.load(), cache_path=out / "bench.sqlite")
    gate = None
    try:
        if not sim.start() or not sim.status.owner:
            raise RuntimeError(sim.status.reason or "需要独立的模拟进程")
        gate = perf.Gate(sim.status.pid)
        if not gate.set_rate(.25):
            perf.apply(sim.status.pid, "低")
        if not sim.warm_up(account,5) or sim.warm_failed:
            raise RuntimeError("热身未完成")
        gd = sim.gamedata
        cases, totals = sample(raw,m,gd,a.scale)
        j = Judge(sim,account,config.load())
        j.gd = gd
        j.priors = Priors.load(SRC,gd,5,account)
        pz = personal.read(SRC,sim,account,5)
        if not pz:
            raise ValueError("没有对应的个人评分")
        rows = []
        pack = dict(history=hist, engine=sim.status.version, cn=gd.version, model=m.golden,
                    seed=844273, scale=a.scale, pool=totals, rows=rows)
        start = time.monotonic()
        for i,(idx,x) in enumerate(cases,1):
            r = evaluate(sim,account,m,j,pz,idx,x)
            rows.append(r)
            pack["summary"] = stats(rows)
            tmp = out / "history.new"
            tmp.write_text(json.dumps(pack, indent=1, ensure_ascii=False), "utf8")
            tmp.replace(out / "history.json")
            print(f"{i}/{len(cases)} {r['kind']} {r['area']} 层 {time.monotonic()-start:.1f}s",flush=True)
        print("完成", pack["summary"])
    finally:
        if gate:
            gate.close()
        sim.close()


if __name__ == "__main__":
    main()
