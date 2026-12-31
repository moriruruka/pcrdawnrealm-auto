"""按运行记录计算刷分效率。只读本地任务，不把未结算的估分当成结算。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import math
from pathlib import Path
import re

LABELS = {"original": "原有策略", "steady": "稳分", "record": "冲榜"}
ROW = re.compile(r"^\s*第\s*\d+\s*趟\s+.+?：([^；]+)；")
POINTS = re.compile(r"；(估分|得分)\s*([0-9,]+)；")
MINUTES = re.compile(r"；(\d+)\s*分钟\s*$")


@dataclass
class Task:
    when: datetime
    policy: str
    seconds: float
    interrupted: bool
    attempts: int = 0
    cleared: int = 0
    short: int = 0
    early: int = 0
    final: list[int] = field(default_factory=list)
    # 每次结算的分数和实际读分标记。分数不明的仍计入结算次数。
    paid: list[tuple[int, bool]] = field(default_factory=list)
    wasted: int = 0
    retreats: list[tuple[str, int | None]] = field(default_factory=list)

    def hit(self, line, confirmed=False):
        return sum(score >= line and (confirmed is False or actual) for score, actual in self.paid)


def reason_group(reason: str) -> str:
    if reason.startswith("没到分"):
        return "终点未达结算线"
    if "第五层分数复核" in reason:
        return "第五层商店上限"
    if "末店第" in reason and "批货已复核" in reason:
        return "第五层货架复核"
    if "首领战" in reason:
        return "首领失利"
    if "极难战" in reason or "普通战" in reason:
        return "道中失利"
    if "估分" in reason or "把握" in reason:
        return "入口估分"
    area = re.search(r"区域\s*([1-5])", reason)
    return f"第 {area[1]} 层路线" if area else "其他撤退"


def parse(record):
    if not isinstance(record, dict) or record.get("key") != "maze":
        return None
    start, end = record.get("started"), record.get("ended")
    if any(type(x) not in (float, int) or not math.isfinite(x) for x in (start, end)) or end < start:
        return None
    cfg = record.get("score_settings")
    policy = "旧记录"
    if isinstance(cfg, dict) and isinstance(cfg.get("score_mode"), str) and cfg.get("score_mode") in LABELS:
        policy = LABELS[cfg["score_mode"]]
        if cfg.get("score_mode") == "record" and type(cfg.get("peak_score")) is int:
            policy += f" {cfg['peak_score']}"
        if cfg.get("spend") is False:
            policy += " · 手动"
        elif type(cfg.get("settle")) is int:
            policy += f" · {cfg['settle'] or '不限'}"
    task = Task(datetime.fromtimestamp(start), policy, end - start, bool(record.get("code")))
    for line in str(record.get("text", "")).splitlines():
        status = ROW.match(line)
        if not status:
            continue
        reason = status[1]
        if reason == "没票停下":
            continue
        task.attempts += 1
        result = POINTS.search(line)
        raw = result[2].replace(",", "") if result else ""
        score = int(raw) if raw and len(raw) <= 6 else 0
        if reason == "打通了":
            task.cleared += 1
            if score:
                task.paid.append((score, result[1] == "得分"))
        elif reason.startswith("没到分"):
            task.short += 1
        elif reason.startswith("撤退"):
            task.early += 1
        if reason.startswith(("没到分", "撤退")):
            match = MINUTES.search(line)
            minutes = int(match[1]) if match and len(match[1]) <= 6 else None
            task.wasted += minutes or 0
            task.retreats.append((reason_group(reason), minutes))
        if score and (reason == "打通了" or reason.startswith(("没到分", "停在最终首领"))):
            task.final.append(score)
    return task


def load(project: Path):
    out, skipped = [], 0
    for path in (project / "logs/runs").glob("*.json"):
        try:
            task = parse(json.loads(path.read_text("utf8")))
            if task is not None:
                out.append(task)
        except (OSError, ValueError, OverflowError, TypeError, RecursionError):
            skipped += 1
    return sorted(out, key=lambda x: x.when, reverse=True), skipped


def aggregate(tasks, threshold=51000, confirmed=False):
    finals = [s for t in tasks for s in t.final]
    paid = [s for t in tasks for s, actual in t.paid if actual or not confirmed]
    hrs = sum(t.seconds for t in tasks) / 3600
    met = sum(t.hit(threshold, confirmed) for t in tasks)

    def avg(xs):
        return int(round(sum(xs) / len(xs))) if xs else None

    return dict(
        tasks=len(tasks),
        hours=round(hrs, 2),
        attempts=sum(t.attempts for t in tasks),
        reached=len(finals),
        mean=avg(finals),
        best=max(finals, default=None),
        cleared=sum(t.cleared for t in tasks),
        read=sum(actual for t in tasks for _, actual in t.paid),
        accepted=len(paid),
        paid_mean=avg(paid),
        paid_best=max(paid, default=None),
        hit=met,
        rate=round(met / hrs, 2) if hrs else None,
        short=sum(t.short for t in tasks),
        early=sum(t.early for t in tasks),
        interrupted=sum(t.interrupted for t in tasks),
        wasted=sum(t.wasted for t in tasks),
    )


def rows(tasks, threshold, confirmed=False):
    def number(x):
        return f"{x:,}" if x is not None else "—"

    groups = {}
    for t in tasks:
        groups.setdefault(t.policy, []).append(t)
    data = []
    for name, items in [("合计", tasks), *groups.items()]:
        m = aggregate(items, threshold, confirmed)
        data.append(
            [
                name,
                m["tasks"],
                m["hours"],
                m["reached"],
                number(m["mean"]),
                number(m["best"]),
                m["cleared"],
                m["read"],
                number(m["paid_mean"]),
                m["hit"],
                number(m["rate"]),
            ]
        )
    return data


def costs(tasks):
    """只分摊运行小结有记录的时间，不推定提前撤退都能节约。"""
    groups = {}
    total = sum(t.wasted for t in tasks)
    for t in tasks:
        for reason, minutes in t.retreats:
            groups.setdefault(reason, []).append(minutes)
    result = []
    for name, values in groups.items():
        known = [v for v in values if v is not None]
        minutes = sum(known)
        share = f"{minutes / total:.1%}" if total and known else None
        result.append((name, len(values), len(known), minutes if known else None, share))
    return sorted(result, key=lambda r: (-(r[3] or 0), -r[1], r[0]))


def bands(tasks, threshold, confirmed=False):
    """固定已经发生的任务时长。统计历史分数分布，不能当作改结算线后的预测。"""
    lines = sorted({50800, 51000, 51600, 52000, 52600, 53000, threshold})
    finals = [v for job in tasks for v in job.final]
    result = []
    for line in lines:
        m = aggregate(tasks, line, confirmed)
        n = sum(v >= line for v in finals)
        result.append((f"{line:,}", n, f"{n / len(finals):.1%}" if finals else None, m["hit"], m["rate"]))
    return result


def period_times(tasks, battles):
    """按实际任务起止时间配对，用胜场中位数分开看游戏计时和现实耗时。"""
    from bisect import bisect_right
    from battle_review import KINDS, median

    windows = sorted((t.when.timestamp(), t.when.timestamp() + t.seconds) for t in tasks)
    starts, ends = [], []
    for start, end in windows:
        if ends and start <= ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(start)
            ends.append(end)
    groups = {k: [] for k in KINDS}
    for x in battles:
        if not x.get("结果") or x.get("种类") not in groups:
            continue
        try:
            time = datetime.fromisoformat(x["时间"]).timestamp()
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
        i = bisect_right(starts, time) - 1
        if i >= 0 and time <= ends[i]:
            groups[x["种类"]].append(x)
    return [
        (k, len(items), median(x.get("游戏秒") for x in items), median(x.get("现实秒") for x in items))
        for k, items in groups.items()
        if items
    ]


def contrast(tasks, selected, battles, threshold, confirmed):
    """同样数量的紧邻任务作参照。仅描述变化，不能据此归因于某一设置。"""
    if not selected:
        return ""
    prior = tasks[len(selected) : 2 * len(selected)]

    def timings(group):
        def show(x):
            return f"{x:.1f}" if x is not None else "—"

        return "　".join(
            f"{k[:2]} {show(game)} / {show(wall)}" for k, n, game, wall in period_times(group, battles)
        )

    now = timings(selected)
    lines = []
    if now:
        lines.append(f"胜场中位数（游戏秒 / 现实秒）　{now}")
    if prior:
        before = aggregate(prior, threshold, confirmed)
        old = timings(prior)
        rate = f"{before['rate']:.2f}" if before["rate"] is not None else "—"
        lines.append(f"此前 {len(prior)} 次任务，每小时达标 {rate} 局" + ("　" + old if old else ""))
    return "\n".join(lines)
