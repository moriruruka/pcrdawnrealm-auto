"""用本次已结束的迷宫实战，在隔离的本机引擎里对比三种选队方法。只读取归档，不连接游戏。"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import socket
import statistics
from tempfile import TemporaryDirectory
import time

import psutil

from bench_timed import (ROOT, SRC, BenchSim, Log, Judge, Account, RunOptions, profiles,
                         config, evaluate, stats, TYPES, TEST)
from longniang_pcr.sim import install
from longniang_pcr.sim.simulator import default_cache_dir
from longniang_pcr.ui.active_maze import ActiveMaze


def session_data(laps, battles, versions, account_digest):
    """逐趟事件和对应的 battles.jsonl 行必须来自同一次运行，包括中途退票的战斗。"""
    if not laps or not battles:
        raise ValueError("没有局面可回放。")
    plans = []
    options = None
    for number, events in enumerate(laps, 1):
        current = None
        lap = next((e for e in events if e["kind"] == "lap"), {})
        if lap.get("trip") != number or not any(e["kind"] == "lap_end" for e in events):
            raise ValueError("运行日志缺趟、未结束或顺序不匹配。")
        if options is None:
            options = lap["options"]
        if options != lap["options"] or options.get("resume"):
            raise ValueError("只重建开局以来选项相同且记录完整的任务。")
        for event in events:
            if event["kind"] == "team_plan":
                current = event
            if event["kind"] != "battle_end" or event.get("result") not in ("win", "lose"):
                continue
            if current is None or len(plans) >= len(battles):
                raise ValueError("缺少战斗记录或编队记录。")
            row = battles[len(plans)]
            if (row["局"] != number or row["公会"] != lap["guild"] or TYPES.get(row["种类"]) != event["battle"]
                    or row["关卡"] != event["quest"] or row["队伍"] != event["teams"]
                    or row["结果"] != (event["result"] == "win") or row["现实秒"] != event["seconds"]
                    or current["teams"] != event["teams"] or current["attempt"] != event["attempt"]):
                raise ValueError(f"第 {number} 趟的实战和编队无法一一对应。")
            plans.append(current)
            current = None
    if len(battles) != len(plans):
        raise ValueError("额外战斗没有对应的编队记录。")
    return dict(versions=versions, account=account_digest, options=options, battles=battles, plans=plans)


def reason(row, plan):
    kind = TYPES.get(row["种类"])
    if kind == "boss":
        return "首领沿用常规搜索"
    if not kind or plan.get("battle") != kind or plan.get("quest") != row["关卡"]:
        return "编队记录不匹配"
    if plan.get("borrowed") != 0 or row["认不出的人数"] or plan.get("unknown") != 0:
        return "借用或未识别角色"
    if row["第几次"] != 1 or row["输过的队"]:
        return "重试"
    if row["金币"] is None or not all(type(v) is int for v in row["遗物"]):
        return "缺少资源信息"
    if len(set(row["名单"])) < 7:
        return "名单不足七人"
    if (len(row["队伍"]) != 1 or len(row["队伍"][0]) != 5 or len(set(row["队伍"][0])) != 5
            or not set(row["队伍"][0]) <= set(row["名单"])):
        return "队伍信息不完整"
    if (kind == "normal") != (row["关卡"] is None):
        return "关卡信息不适用"
    return ""


def idle():
    # 实战会切换记录目录，运行结束后才允许启动测试。测试期间发现新活动就收工。
    if ActiveMaze.current(SRC) is not None:
        raise RuntimeError("检测到实战任务，请等迷宫任务结束再测试。")
    recent = [p for p in (SRC / "logs/laps").glob("*_maze/events.jsonl")]
    if any(time.time() - p.stat().st_mtime < 20 for p in recent):
        raise RuntimeError("实战日志仍在更新，请等迷宫任务结束再测试。")


def save(out, obj):
    tmp = out.with_suffix(".part")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
    tmp.replace(out)


@contextmanager
def isolated(cfg, versions, account, parent):
    """分离模拟服务、端口、数据、快照、结果缓存和工作目录。只在副本上固定当时的版本。"""
    idle()
    source = Path(install.server_dir(cfg))
    cache = Path(cfg["sim"].get("persistent_data_path") or default_cache_dir())
    version = install.version_of(source)
    cn = versions["cn_version"]
    if version != versions["version"] or not (cache / f"prod{cn}.db").is_file():
        raise ValueError("实战使用的引擎或国服库已改变。")
    previous = os.environ.get("LNPCR_RUNTIME")
    with TemporaryDirectory(prefix="search-", dir=parent) as tmp:
        path = Path(tmp).resolve()
        server, data = path / version / "server", path / "pcrcalc_data"
        shutil.copytree(source, server)
        shutil.copytree(cache, data)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cfg["sim"].update(server_dir=str(server), persistent_data_path=str(data), port=port,
                          version_data=dict(useJP=False, useLatestProd=False, BossVersionCN=int(cn)))
        os.environ["LNPCR_RUNTIME"] = str(path)
        sim = None
        try:
            sim = BenchSim(cfg, cache_path=path / "test.sqlite", snapshot_dir=path / "snapshots",
                           server_log=path / "server.log")
            if sim.state_file.parent.resolve() != path.resolve():
                raise RuntimeError("临时模拟环境未隔离。")
            if not sim.start() or not sim.status.owner or sim.status.port != port:
                raise RuntimeError(sim.status.reason or "未能独立启动模拟。")
            if (sorted(sim.status.data_versions) != sorted(versions["data_versions"])
                    or sim.status.cn_version != cn or sim.status.version != version):
                raise RuntimeError(f"模拟版本与实战不一致 {sim.status.data_versions!r}")
            if not sim.warm_up(account, 5) or sim.warm_failed:
                raise RuntimeError("模拟热身未通过。")
            yield sim
        finally:
            if sim:
                sim.close()
            if previous is None:
                os.environ.pop("LNPCR_RUNTIME", None)
            else:
                os.environ["LNPCR_RUNTIME"] = previous


def compare(rows):
    """按相同局面和相同种子对齐。战斗时间只对双方都胜利的测试求差。"""
    out = {}
    for kind in ("normal", "extreme"):
        subset = [r for r in rows if r["kind"] == kind]
        if not subset:
            continue
        by = out[kind] = {}
        for base, other in (("standard", "economy"), ("standard", "onnx_dml"), ("economy", "onnx_dml")):
            pairs = [(r["scores"][base], r["scores"][other]) for r in subset]
            outcomes = [(a, b) for x, y in pairs for a, b in zip(x["holdout"], y["holdout"], strict=True)]
            both = [b - a for a, b in outcomes if a is not None and b is not None]
            by[base + "_to_" + other] = dict(
                same_team=sum(x["team"] == y["team"] for x, y in pairs),
                win_to_loss=sum(a is not None and b is None for a, b in outcomes),
                loss_to_win=sum(a is None and b is not None for a, b in outcomes),
                both_won=len(both),
                game_change=round(statistics.mean(both), 3) if both else None,
                total_wall_change=round(sum(y["wall"] - x["wall"] for x, y in pairs), 3),
            )
    return out


def run(pack, out, repeats):
    cfg = config.load()
    cfg["root"] = str(SRC)
    opts = RunOptions.from_dict(pack["options"])
    acc_file = profiles.active_path(SRC)
    if hashlib.sha256(acc_file.read_bytes()).hexdigest() != pack["account"]:
        raise ValueError("当前练度文件与实战时不同。")
    if int(cfg["maze"].get("difficulty", 5)) != 5 or opts.search_mode != "standard":
        raise ValueError("此回放适用于难度 5 的常规搜索实战。")
    account = Account.load(acc_file)
    cfg["judge"].update(seconds=opts.judge_seconds(), background=False, perf_level=opts.perf,
                        objective=opts.objective, score_mode=opts.score_mode,
                        search_mode="onnx_dml", prior_mode=opts.prior_mode)
    data = pack["battles"]
    reasons = [reason(row, plan) for row, plan in zip(data, pack["plans"], strict=True)]
    picks = [i for i, why in enumerate(reasons) if not why]
    if not picks:
        raise ValueError("没有符合回放条件的首次编队。")
    rng = random.Random(302145)
    rng.shuffle(picks)
    versions = pack["versions"]
    print("入选", len(picks), "排除", Counter(x for x in reasons if x), flush=True)
    for i in picks:
        if data[i]["预计"].get("国服库") != versions["cn_version"]:
            raise ValueError("部分战斗的国服库不同。")
    out.parent.mkdir(parents=True, exist_ok=True)
    with isolated(cfg, versions, account, out.parent) as sim:
        log = Log()
        judge = Judge(sim, account, cfg, log)
        try:
            judge.start()
            if not judge.candidates.ready.wait(35) or not judge.candidates.status.get("ready"):
                raise RuntimeError(judge.candidates.status)
            proc = psutil.Process(sim.status.pid)
            rows = []
            report = dict(versions=versions, provider=judge.candidates.status.get("provider"), options=pack["options"],
                          cache=False, eligible=len(picks), excluded=dict(Counter(x for x in reasons if x)),
                          seeds=list(TEST), repetitions=repeats, rows=rows, complete=False)
            print("后端", report["provider"], "引擎", sim.status.version, sim.status.data_versions, flush=True)
            for rep in range(repeats):
                for n, ix in enumerate(picks):
                    idle()
                    row = data[ix]
                    item = evaluate(judge, proc, n+rep, ix, row, details=True)
                    item.update(repeat=rep, enemy=row["敌人"], time=row["时间"])
                    rows.append(item)
                    report["requests"] = [e for e in log.items if e["kind"] == "onnx_candidates"]
                    save(out, report)
                    print(rep+1, n+1, "/", len(picks), row["种类"], row["敌人"],
                          [(m, x["wins"], x.get("wall")) for m, x in item["scores"].items()], flush=True)
            report["summary"] = stats(rows)
            report["paired"] = compare(rows)
            report["complete"] = True
        finally:
            judge.close()
        report["gate"] = [x for x in log.items if x["kind"] in ("gate", "gate_close")]
        save(out, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="本次的输入归档")
    parser.add_argument("out", type=Path, help="独立的输出 JSON")
    parser.add_argument("--repeats", type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args()
    if args.out.exists() or args.out.suffix != ".json":
        parser.error("请指定未使用的 .json 路径")
    run(json.loads(args.session.read_text("utf-8")), args.out, args.repeats)
