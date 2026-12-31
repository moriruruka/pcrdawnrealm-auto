"""用当前账号与本地模拟器估计角色在随机队伍中的边际贡献，仅用于候选排序。"""
from __future__ import annotations

import hashlib
import json
import math
import random
from pathlib import Path

import numpy as np

from longniang_pcr.judge.search import QuestInfo, share
from longniang_pcr.sim.request import Battle, REQUEST_FORMAT

VERSION = 1
ROUNDS = 6


def _training_ids(sim, account):
    gd = sim.gamedata
    return set(gd.npc) & set(gd.units) & set(account.units)


def identity(sim, account, difficulty):
    key = dict(format=VERSION, request=REQUEST_FORMAT, account=sim.account_fp(account),
               program=sim.status.program, data=sorted(sim.status.data_versions),
               difficulty=difficulty, rounds=ROUNDS)
    blocked = sim.deferred_for(account) if hasattr(sim, "deferred_for") else ()
    if isinstance(blocked, (tuple, list, set, frozenset)) and blocked:
        skipped = sorted(_training_ids(sim, account).intersection(blocked))
        if skipped:
            # 单独保存临时评分和断点，不覆盖完整评分。正常运行时沿用原有文件名。
            key["deferred"] = skipped
    return key


def path_for(root, key):
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]
    return Path(root) / "data" / "learned" / "personal" / (digest + ".json")


def targets(gd, difficulty):
    return sorted({q.id for kind, area in (("normal", 5), ("extreme", 5), ("boss", 3), ("boss", 5))
                   for q in gd.quests_for(kind, area, difficulty)})


def _scores(root, key, required, expected):
    try:
        data = json.loads(path_for(root, key).read_text("utf-8"))
        z = {int(q): {int(uid): float(val) for uid, val in scores.items()}
             for q, scores in data["z"].items()}
        if (key == data["identity"] and required and sorted(z) == required and len(expected) >= 5 and
                all(set(scores) == expected and all(math.isfinite(x) for x in scores.values()) for scores in z.values())):
            return z
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
        pass
    return {}


def _available(root, sim, account, difficulty):
    key = identity(sim, account, difficulty)
    ids = _training_ids(sim, account)
    quests = targets(sim.gamedata, difficulty)
    if "deferred" in key:
        # 同版本已经有完整评分时，只隐藏本次无法模拟的角色，避免要求用户重练。
        base = {k: v for k, v in key.items() if k != "deferred"}
        full = _scores(root, base, quests, ids)
        ids -= set(key["deferred"])
        if full and len(ids) >= 5:
            return {q: {u: v for u, v in z.items() if u in ids} for q, z in full.items()}, path_for(root, base)
    return _scores(root, key, quests, ids), path_for(root, key)


def read(root, sim, account, difficulty):
    return _available(root, sim, account, difficulty)[0]


def groups(units, quest, rounds=ROUNDS):
    """每轮无放回分组，尾队由本轮开头补足。不同关卡用不同的随机排列。"""
    rng = random.Random(56717 + quest)
    ids = sorted(units)
    if len(ids) < 5:
        raise ValueError("可用于模拟的角色不足 5 人")
    for i in range(rounds):
        rng.shuffle(ids)
        padded = ids + ids[:(-len(ids)) % 5]
        for n in range(0, len(padded), 5):
            yield tuple(sorted(padded[n:n+5])), 666 + i * 17


def estimate(ids, groups_, outcomes, quest):
    """把队伍成绩回归到 5 位成员。岭惩罚压低少数幸运搭配的影响，整关标准化。"""
    idx = {u: i for i, u in enumerate(ids)}
    valid = [(t, o) for (t, seed), o in zip(groups_, outcomes, strict=True) if o and o.ok]
    if len(valid) < len(groups_) * 0.97:
        raise RuntimeError(f"关卡 {quest.id} 只有 {len(valid)}/{len(groups_)} 场有效，请检查战斗资源")
    x = np.zeros((len(valid), len(ids)))
    y = np.zeros(len(valid))
    q = QuestInfo(quest.id, quest.kind == "boss", sum(e.hp for e in quest.enemies))
    top = max(o.damage for _, o in valid)
    for n, (team, o) in enumerate(valid):
        x[n, [idx[u] for u in team]] = 1.0
        y[n] = (1.0 + 0.45 * max(0, 1.0 - o.seconds / 90)) if o.won else 0.85 * share(o, q, top)
    if x.sum(axis=0).min() < 2:
        raise RuntimeError(f"关卡 {quest.id} 的角色样本不完整，保留断点")
    beta = np.linalg.solve(x.T @ x + np.eye(len(ids)) * 6, x.T @ (y - y.mean()))
    return (beta - beta.mean()) / max(1e-6, float(beta.std())), len(valid), sum(o.won for _, o in valid)


def _save(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")), "utf-8")
    tmp.replace(p)


def train(root, sim, account, difficulty, stop, progress=print):
    gd = sim.gamedata
    key = identity(sim, account, difficulty)
    path = path_for(root, key)
    checkpoint = path.with_suffix(".partial")
    ids = sorted(_training_ids(sim, account) - set(key.get("deferred", ())))
    quests = targets(gd, difficulty)
    if not quests or len(ids) < 5:
        raise ValueError("请先扫描练度并更新国服数据")
    existing, source = _available(root, sim, account, difficulty)
    if existing:
        progress("这份练度和国服数据已有匹配评分，无需重算。")
        return source
    if "deferred" in key:
        progress("本次暂不训练 " + "、".join(map(str, key["deferred"])) + "，评分另存。")
    partial = {"identity": key, "ids": ids, "tasks": {}}
    if checkpoint.exists():
        try:
            d = json.loads(checkpoint.read_text("utf-8"))
            if d.get("identity") == key and d.get("ids") == ids:
                for q in quests:
                    row = d["tasks"].get(str(q))
                    if (row and len(row["z"]) == len(ids) and all(math.isfinite(x) for x in row["z"])
                            and 0 <= row["wins"] <= row["valid"] <= ROUNDS * math.ceil(len(ids) / 5)
                            and row["valid"] >= ROUNDS * math.ceil(len(ids) / 5) * 0.97):
                        partial["tasks"][str(q)] = row
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            progress("部分断点无法读取，重新计算缺失的关卡。")
    progress(f"按本账号模拟 {len(ids)} 人、{len(quests)} 关，每关 {ROUNDS} 轮。可停止后续算。")
    for i, qid in enumerate(quests, 1):
        stop.check()
        if str(qid) in partial["tasks"]:
            continue
        samples = list(groups(ids, qid))
        out = []
        for part in range(0, len(samples), 48):
            stop.check()
            batch = [Battle(qid, difficulty, t, t, (), 5000, seed) for t, seed in samples[part:part + 48]]
            out.extend(sim.run(batch, account, boss_hp=gd.quests[qid].kind == "boss", use_cache=False, store=False))
            if identity(sim, account, difficulty) != key:
                raise RuntimeError("模拟器或数据版本变化，请重新生成评分")
        z, valid, won = estimate(ids, samples, out, gd.quests[qid])
        partial["tasks"][str(qid)] = dict(z=z.tolist(), valid=valid, wins=won)
        _save(checkpoint, partial)
        progress(f"账号评分 {i}/{len(quests)} · 关卡 {qid} · 有效 {valid}/{len(samples)} 场")
    # 多关汇总减小小样本噪声，保留此关偏好。没有加载任何公用训练表。
    matrix = np.array([partial["tasks"][str(q)]["z"] for q in quests])
    common = matrix.mean(axis=0)
    common /= max(float(common.std()), 1e-6)
    result = {}
    for q, row in zip(quests, matrix, strict=True):
        scores = 0.7 * common + 0.3 * row
        result[str(q)] = {str(uid): round(float(v), 5) for uid, v in zip(ids, scores, strict=True)}
    _save(path, dict(identity=key, z=result, valid=sum(x["valid"] for x in partial["tasks"].values()),
                     wins=sum(x["wins"] for x in partial["tasks"].values())))
    if not read(root, sim, account, difficulty):
        raise RuntimeError("个人评分复查未通过，未启用")
    checkpoint.unlink(missing_ok=True)
    progress("本账号评分已生成。可在选项中选择评分来源。")
    return path
