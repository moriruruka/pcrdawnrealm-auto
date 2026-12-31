"""可选的快速模式。只在首战短耗时且多种子模拟齐全时使用快速结果。"""
from __future__ import annotations
import time
from . import onet
from .search import SEEDS


def trial(ev, quests, roster, prior, openings, qseed, *, ranked=(), deadline=None, generic=False):
    """已知关跑两批，再复检四队。未知普通关在最难六关分别验证两队。"""
    if len(roster) < 7 or not quests or (deadline and deadline <= time.time()):
        return None
    batch, rounds, finals = (12, 1, 2) if generic else (24, 2, 4)
    seeds = list(ranked[:9]) + list(openings)
    budget = onet.Budget(deadline=deadline, max_teams=batch * rounds)
    _, scores = onet.quick_one(ev, quests, roster, 5, budget, prior, openings=seeds,
                               batch=batch, rng_seed=qseed, finals=finals)
    for sc in scores:
        if (sc.seeds == len(SEEDS) and sc.runs == len(SEEDS) * len(quests) and sc.win == 1.0
                and sc.seconds is not None and 0 < sc.seconds <= (15 if generic else 32)):
            return sc
    return None
