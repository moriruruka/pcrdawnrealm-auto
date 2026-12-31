"""预热里只有个别队失败时，交叉检查是哪一张卡。正常预热不追加请求。"""
from __future__ import annotations

from .request import Battle


MAX_GROUPS = 2
TRANSIENT = ("timeout", "time out", "connect", "network", "download", "socket", "http",
             "cancel", "stuck", "超时", "卡死", "网络", "下载", "未回答", "没有回答", "取消", "断开")


def _error(answer):
    """仅用引擎明确报告的错误。输掉战斗、未收到结果及下载故障均不能证明某个角色有问题。"""
    if answer is None or answer.ok:
        return ""
    text = str(answer.message or "").strip().lower()
    return "" if any(word in text for word in TRANSIENT) else text


def isolate(battles, outcomes, evaluate):
    """同一个角色在不同关卡、不同队友下单独触发相同错误时，本次会话暂缓。"""
    if not battles or len(battles) != len(outcomes):
        return ()
    # warm_battles 先用最后一关分组覆盖所有角色，随后以第一组遍历关卡。
    # 排除末尾重测第一组的那一场。关卡遍历里的失败不能用来定位某个角色。
    anchor = battles[-1].quest
    groups = []
    for b, o in zip(battles[:-1], outcomes[:-1]):
        if b.quest != anchor:
            break
        groups.append((b, o))
    broken = [(b, _error(o)) for b, o in groups if o is None or not o.ok]
    if not 1 <= len(broken) <= MAX_GROUPS or not all(reason for _, reason in broken):
        return ()
    good = [b.team for b, o in groups if o is not None and o.ok and len(b.team) == 5]
    if len(good) < 2:
        return ()
    suspects = {u: err for b, err in broken for u in b.team}
    first = battles[0].team
    # 第一队打所有关。它本身有问题时，选两个不同的关单独验证。
    suspect_first = any(u in suspects for u in first)
    levels = list(dict.fromkeys(b.quest for b, o in zip(battles[len(groups):], outcomes[len(groups):])
                               if b.quest != anchor and (suspect_first or (o and o.ok))))
    if len(levels) < 2 or not suspects:
        return ()
    candidates = set(suspects)
    for i in (0, 1):
        team = good[i]
        players = list(suspects)
        if i:
            players.reverse()
        # 同轮头尾各一支对照队。每次只替换最后一位，第二轮换队友、关卡、种子和测试次序。
        trials = [team, *(team[:4] + (u,) for u in players), team]
        checks = evaluate([Battle(levels[i], battles[0].difficulty, t, t, (), 0, 9601+i) for t in trials])
        if len(checks) != len(trials) or not all(checks[j] and checks[j].ok for j in (0, -1)):
            return ()
        candidates &= {u for u, o in zip(players, checks[1:-1]) if _error(o) == suspects[u]}
        if not candidates:
            return ()
    return tuple(sorted(candidates)) if len(candidates) <= MAX_GROUPS else ()
