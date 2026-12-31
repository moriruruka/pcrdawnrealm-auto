"""只读历史记录并用本机引擎回放原先出战的角色缺资料时的备选方案。不控制游戏。"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import random
import tempfile
from unittest.mock import patch

from verify_search import ROOT, SRC, Account, Judge, RunOptions, RunState, Fight, Simulator, config, profiles, Log
from longniang_pcr.judge.search import SEEDS, Situation
from longniang_pcr.sim.availability import UnitCoverage
from longniang_pcr.sim.gamedata import GameData

UNIT = 136301
HELD_OUT = tuple(random.Random(136301).sample(range(10000, 60000), 40))
assert not set(SEEDS).intersection(HELD_OUT)


def sweep(gd, account):
    """每次只让一名已有角色缺少两种练度，逐一检查同批队伍和恢复路径。"""
    from longniang_pcr.sim.availability import prepare_batch
    from longniang_pcr.sim.request import Battle
    current = UnitCoverage.read(gd, account)
    group = tuple(sorted(current.usable))
    if len(group) < 6:
        raise ValueError("可用角色不足 6 人，无法对照替换前后的两支队伍。")
    data, profile = copy.copy(gd), copy.copy(account)
    npc, own = 0, 0
    for u in group:
        data.npc = dict(gd.npc)
        profile.units = dict(account.units)
        data.npc.pop(u, None)
        profile.units.pop(u, None)
        coverage = UnitCoverage.read(data, profile)
        assert coverage.usable == current.usable - {u}
        good = tuple(i for i in group[:6] if i != u)[:5]
        bad = (*good[:4], u)
        batch, rejected = prepare_batch([Battle(1, 5, team, group, (), 0, 1) for team in (bad, good)], coverage)
        assert set(rejected) == {0} and batch[1].team == good
        assert batch[1].owned == tuple(i for i in group if i != u)
        if u in gd.npc:
            assert UnitCoverage.read(gd, profile).allows(u, borrowed=True)
            npc += 1
        if u in account.units and gd.units[u].playable:
            restored = UnitCoverage.read(data, account)
            assert restored.allows(u) and not restored.allows(u, borrowed=True)
            own += 1
    return dict(units=len(group), npc_restored=npc, account_restored=own, unaffected=len(group))


def historical(gd, account, rows):
    coverage = UnitCoverage.read(gd, account)
    rosters = [x["名单"] for x in rows]
    teams = [t for x in rows for t in x["队伍"]]
    summary = dict(rosters=len(rosters), teams=len(teams), with_unit=sum(UNIT in r for r in rosters),
                   deployed=sum(UNIT in t for t in teams),
                   changed_rosters=sum(tuple(r) != coverage.roster(r) for r in rosters),
                   changed_teams=sum(tuple(t) != coverage.roster(t) for t in teams))
    # 日志没有借人旗标。此处仅验证每个编号在国服和账号下可用，不假设账号拥有借来的角色。
    return summary


def holdout(sim, acc, sit, quest, team):
    checks = [sit.battle(quest, tuple(team), s) for s in HELD_OUT]
    result = sim.run(checks, acc, use_cache=False, store=False)
    assert len(result) == len(checks) and all(x and x.ok for x in result)
    return dict(won=sum(o.won for o in result), tested=len(result),
                seconds_sum=round(sum(o.seconds for o in result if o.won), 3))


def replay(sim, cfg, acc, rows):
    gd = sim.gamedata
    missing = copy.copy(gd)
    missing.npc = {u: d for u, d in gd.npc.items() if u != UNIT}
    profile = copy.deepcopy(acc)
    profile.units.pop(UNIT, None)
    assert UNIT in UnitCoverage.read(missing, profile).no_build
    samples = [(n, x) for n, x in enumerate(rows) if x["种类"] == "极难战斗" and len(x["队伍"]) == 1
               and UNIT in x["队伍"][0] and not x["认不出的人数"] and x["金币"] is not None
               and x["关卡"] in gd.quests and x["第几次"] == 1 and not x["输过的队"]
               and len(set(x["队伍"][0])) == 5 and len(set(x["名单"])) >= 6
               and set(x["队伍"][0]) <= set(x["名单"]) and all(type(r) is int and r in gd.relics for r in x["遗物"])]
    if not samples:
        raise RuntimeError("没有可回放的 136301 参战记录。")
    results = []
    post = sim._post
    monitored = 0

    def guard(items, **kwargs):
        nonlocal monitored
        for item in items:
            assert UNIT not in item["LabyrinthOwnedUnitIds"]
            assert all(p["unitId"] != UNIT for p in item["PlayerList"])
        monitored += len(items)
        return post(items, **kwargs)

    for n, x in samples:
        sit = Situation.of(x["名单"], x["遗物"], x["金币"], 5)
        results.append(dict(index=n, area=x["层"], quest=x["关卡"], size=len(x["名单"]),
                            logged=holdout(sim, acc, sit, x["关卡"], x["队伍"][0])))
    picks = []
    j = Judge(sim, profile, cfg)
    sim.gamedata = missing
    try:
        j.start()
        with patch.object(sim, "_post", side_effect=guard):
            for (_, x), row in zip(samples, results, strict=True):
                state = RunState(area=x["层"], roster=x["名单"], relics=x["遗物"],
                                 fight=Fight(kind="extreme", quest=x["关卡"]))
                state.hud.coins = x["金币"]
                j.evs.clear()
                ans = j.team(state)
                assert len(ans.teams) == 1 and len(ans.teams[0]) == len(set(ans.teams[0])) == 5
                sit = j.situation(state)
                assert UNIT not in sit.roster and set(ans.teams[0]) <= set(sit.roster)
                assert ans.sims and ans.predicted["验证数"] > 0
                picks.append(tuple(ans.teams[0]))
                row.update(masked=holdout(sim, profile, sit, x["关卡"], ans.teams[0]),
                           kept=len(set(x["队伍"][0]) & set(ans.teams[0])), verified=ans.predicted["验证数"])
                print("重新选队", row["index"], row["masked"], flush=True)
    finally:
        j.close()
        sim.gamedata = gd
    # 实战仍保留已招募角色带来的遗物效果。用完整名单和同一份账号做最终对照。
    for (_, x), row, team in zip(samples, results, picks, strict=True):
        sit = Situation.of(x["名单"], x["遗物"], x["金币"], 5)
        row["replacement"] = holdout(sim, acc, sit, x["关卡"], team)
    return dict(cases=results, monitored=monitored, invalid=0)

def inject(sim, account):
    """保留实际请求和返回值，在内存中把指定角色的成功响应改成明确错误。"""
    real = sim._post
    injected = sent = 0

    def reject(items, **kwargs):
        nonlocal injected, sent
        results = real(items, **kwargs)
        sent += len(items)
        for i, item in enumerate(items):
            if any(p["unitId"] == UNIT for p in item["PlayerList"]):
                assert results[i]["Success"]
                results[i] = {"Success": False, "Message": "Synthetic test error for one character"}
                injected += 1
        return results

    # 不向共享状态写入测试故障，也不从共享状态直接复用健康结果。
    with patch.object(sim, "_read_state", return_value=None), patch.object(sim, "_post", side_effect=reject):
        assert sim.warm_up(account, 5)
    assert sim.warm_failed == 1 and sim.deferred_for(account) == (UNIT,)
    assert injected == 4
    total = len(sim.warm_battles(account, 5))
    assert 0 < sent - total <= 25
    # 重新加载这次真实、健康的预热记录，应立即恢复。
    assert sim.warm_up(account, 5)
    assert not sim.warm_failed and not sim.deferred_for(account)
    return dict(unit=UNIT, warm=total, injected=injected, checks=sent-total, recovered=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--history-only", action="store_true", help="只检查历史名单和出战队伍，不启动引擎")
    args = parser.parse_args()
    account = Account.load(profiles.active_path(SRC))
    rows = [json.loads(x) for x in (SRC / "logs/battles.jsonl").read_text("utf-8-sig").splitlines() if x.strip()]
    if not __debug__:
        raise RuntimeError("此脚本依赖断言，请使用普通 Python 模式。")
    if args.history_only:
        gd = GameData.load(max((SRC / "data/gamedata").glob("cn_*.json")))
        print(gd.version, historical(gd, account, rows), sweep(gd, account))
        return
    if (ROOT / "state/sim_server.json").exists() or (ROOT / "state/desktop.lock").exists():
        raise RuntimeError("请先关闭当前目录的桌面工具和其他模拟测试。")
    folder = ROOT / ".build/qa"
    folder.mkdir(exist_ok=True, parents=True)
    cfg = config.load()
    cfg["root"] = str(SRC)
    opts = RunOptions(perf="中", think=3, boss_think=20, search_mode="standard", prior_mode="public")
    cfg["judge"].update(seconds=opts.judge_seconds(), background=False, perf_level=opts.perf,
                        search_mode=opts.search_mode, prior_mode=opts.prior_mode)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        sim = Simulator(cfg, log=Log(), cache_path=Path(tmp) / "unit-history.sqlite")
        try:
            if not sim.start() or not sim.status.owner:
                raise RuntimeError("需要独立的模拟服务")
            if not sim.warm_up(account, 5) or sim.warm_failed:
                raise RuntimeError("预热未取得全部有效结果")
            data = dict(cn=sim.status.cn_version, program=sim.status.version, warm_recovered=sim.warm_recovered,
                        historic=historical(sim.gamedata, account, rows), sweep=sweep(sim.gamedata, account))
            print(data, flush=True)
            data["replay"] = replay(sim, cfg, account, rows)
            data["injection"] = inject(sim, account)
            print("故障注入", data["injection"], flush=True)
        finally:
            sim.close()
    (folder / "unit-history.json").write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n","utf8")


if __name__ == "__main__":
    main()
