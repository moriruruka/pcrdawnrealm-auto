"""对照咲恋难度五的本机战绩。只读取历史文件，输出不含名单和账号标识的统计。"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from longniang_pcr.maze.score import score_if_cleared
from longniang_pcr.maze.scoreplan import forecast
from longniang_pcr.maze.guilds import SCORE_DEFAULT
import score_review
import battle_review

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
CUTOFF = datetime(2026, 12, 16, 19, 57)
WANT = 51000


def completions():
    data = {}
    backups = sorted((SRC / "logs/stat-backups").glob("*/guilds.json"))
    for path in [*backups, SRC / "data/learned/guilds.json"]:
        if not path.is_file():
            continue
        guilds = json.loads(path.read_text("utf-8-sig")).get("runs", {})
        for x in guilds.get(SCORE_DEFAULT, []):
            data[x["t"]] = x
    return sorted(data.values(), key=lambda x: x["t"])


def align(history, battles, coin_checks=None):
    """从倒数两场极难战的战前快照恢复第五层可变格之后的状态。斗技场的额外战斗不加地图分。"""
    first = [
        (datetime.fromisoformat(b["时间"]), b)
        for b in battles
        if b["公会"] == SCORE_DEFAULT and b["第几次"] == 1
    ]
    for run in history:
        end = datetime.fromisoformat(run["t"])
        segment = [b for t, b in first if -5 <= (end - t).total_seconds() <= run["minutes"] * 60 + 5]
        normals = tuple(sum(b["层"] == a and b["种类"] == "普通战斗" for b in segment) for a in range(1, 6))
        if normals != (2, 1, 1, 1, 1):
            continue
        area = [b for b in segment if b["层"] == 5]
        ex = [b for b in area if b["种类"] == "极难战斗"]
        if (
            not area
            or area[0]["种类"] != "普通战斗"
            or len(ex) not in (2, 3)
            or (end - datetime.fromisoformat(area[0]["时间"])).total_seconds() > 1050
        ):
            continue
        if any(b["金币"] is None or not b["结果"] for b in ex):
            continue
        estimates = []
        for i, b in enumerate(ex[-2:]):
            chars = len(b["名单"]) + b["认不出的人数"]
            base = score_if_cleared(chars, len(b["遗物"]), 6, 4 + i) + (5600, 2600)[i]
            estimate = forecast(base, b["金币"], 2 - i, WANT)
            # 时间戳对应已打完这一仗。只计之后到终点的墙钟跨度，未扣掉提前撤退操作本身。
            tail = max(0, (end - datetime.fromisoformat(b["时间"])).total_seconds())
            estimates.append((estimate, tail))
        if estimates[0][0].base != estimates[1][0].base:
            continue
        boss = next((b for b in area if b["种类"] == "首领战"), None)
        if (
            boss
            and score_if_cleared(len(boss["名单"]) + boss["认不出的人数"], len(boss["遗物"]), 6, 6)
            != run["score"]
        ):
            continue
        if coin_checks is not None and ex[-2]["游戏秒"] is not None:
            coin_checks.append(ex[-1]["金币"] - ex[-2]["金币"] + 15 * ex[-2]["游戏秒"])
        yield end, run["score"], estimates


def overview(rows):
    count = len(rows)
    if not rows:
        return dict(cases=0)
    stop = Counter()
    mistakes = 0
    minutes = 0
    for _, score, estimates in rows:
        for i, (e, tail) in enumerate(estimates):
            if e.upper < WANT:
                stop[(2, 4)[i]] += 1
                minutes += tail / 60
                mistakes += score >= WANT
                break
    return dict(
        cases=count,
        met=sum(s >= WANT for _, s, _ in rows),
        mean_abs_error=round(mean(abs(v[0][0].mean - s) for _, s, v in rows), 1),
        upper_under_actual=sum(any(e.upper < s for e, _ in v) for _, s, v in rows),
        under_6pc=sum(v[0][0].probability < 0.06 for _, s, v in rows),
        false_below_6pc=sum(v[0][0].probability < 0.06 and s >= WANT for _, s, v in rows),
        stop_col2=stop[2],
        stop_col4=stop[4],
        false_stops=mistakes,
        remaining_minutes=round(minutes, 2),
    )


def extra_extremes(archive, battles):
    # 第一队、同公会、标准普通战数量。额外极难是对斗技场等事件的近似，不计地图格。
    bins = defaultdict(list)
    for x in archive:
        end = datetime.fromisoformat(x["t"])
        segment = [
            b
            for b in battles
            if b["公会"] == SCORE_DEFAULT
            and b["第几次"] == 1
            and -5 <= (end - datetime.fromisoformat(b["时间"])).total_seconds() <= x["minutes"] * 60 + 5
        ]
        normal = tuple(sum(b["层"] == a and b["种类"] == "普通战斗" for b in segment) for a in range(1, 6))
        if normal != (2, 1, 1, 1, 1):
            continue
        extra = sum(b["种类"] == "极难战斗" for b in segment) - 6
        bins[extra].append(x["score"])
    return {
        k: dict(
            n=len(v),
            avg=round(mean(v)),
            best=max(v),
            passed=sum(s >= WANT for s in v),
            high=sum(s >= 52000 for s in v),
        )
        for k, v in sorted(bins.items())
    }


def report():
    archive = completions()
    jobs, skipped = score_review.load(SRC)
    jobs = [j for j in jobs if j.when >= CUTOFF]
    battles, bad = battle_review.load(SRC / "logs/battles.jsonl")
    coin_checks = []
    aligned = list(align(archive, battles, coin_checks))
    return dict(
        saved_finals=len(archive),
        saved_best=max((v["score"] for v in archive), default=None),
        skipped_jobs=skipped,
        skipped_battles=bad,
        since=CUTOFF.isoformat(),
        threshold=WANT,
        all_finals=score_review.aggregate(jobs, WANT),
        confirmed_only=score_review.aggregate(jobs, WANT, True),
        times=score_review.period_times(jobs, battles),
        retreats=score_review.costs(jobs),
        thresholds=score_review.bands(jobs, WANT),
        extra_extremes=extra_extremes(archive, battles),
        gold_plus_15_per_second=Counter(coin_checks),
        old=overview([r for r in aligned if r[0] < CUTOFF]),
        recent=overview([r for r in aligned if r[0] >= CUTOFF]),
    )


if __name__ == "__main__":
    data = report()
    out = ROOT / ".build/bench/score-history.json"
    out.parent.mkdir(exist_ok=True, parents=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")
    print(json.dumps(data, ensure_ascii=False))
