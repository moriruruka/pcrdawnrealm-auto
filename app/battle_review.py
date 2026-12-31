"""战斗记录的实测统计。保留旧日志的口径，略过不完整的行。"""
from __future__ import annotations
import json
import statistics

KINDS = ("普通战斗", "极难战斗", "首领战")


def load(path):
    rows, skipped = [], 0
    if path.is_file():
        with path.open(encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                try:
                    x = json.loads(line)
                    if (not isinstance(x, dict) or x.get("种类") not in KINDS or type(x.get("结果")) is not bool
                            or not isinstance(x.get("预计"), dict)):
                        raise ValueError()
                    rows.append(x)
                except (ValueError, TypeError):
                    skipped += 1
    return rows, skipped


def median(vals):
    arr = [x for x in vals if type(x) in (int, float) and 0 <= x <= 10**8]
    return round(statistics.median(arr), 1) if arr else None


def summary(rows, mode=None, limit=0):
    if mode:
        rows = [x for x in rows if x["预计"].get("搜索模式", "legacy") == mode]
    if limit:
        rows = rows[-limit:]
    risks = [x for x in rows if x["预计"].get("赢") is True and not x["结果"]]
    table = []
    for kind in KINDS:
        group = [x for x in rows if x["种类"] == kind]
        if not group:
            continue
        wins = [x for x in group if x["结果"]]
        table.append([kind, len(group), len(wins), f"{len(wins)/len(group):.1%}",
                      median(x.get("游戏秒") for x in wins), median(x.get("现实秒") for x in wins),
                      median(x["预计"].get("选队秒") for x in group)])
    recent = []
    for x in reversed(risks[-80:]):
        p=x["预计"]
        v=p.get("胜率")
        recent.append([str(x.get("时间",""))[5:16],x.get("层"),x.get("敌人") or x.get("种类"),
                       x.get("关卡"), f"{v:.0%}" if type(v) in (int,float) else None,
                       p.get("验证数"), x.get("游戏秒")])
    return len(rows),sum(not x["结果"] for x in rows),table,len(risks),recent
