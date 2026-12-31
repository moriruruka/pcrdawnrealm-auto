"""子流程：三选一。战斗后的招募、遗物、连结印记——选哪个只问判断模块，这里只管读候选、点、当场记账。

按原来的卡片列号点击。只有一个可用于选队的新角色时，直接选它。
"""
from __future__ import annotations

import json
from typing import Any

from longniang_pcr.judge.answers import Choice
from longniang_pcr.maze import events
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

BUTTON_WAITS = 6            # 页面刚出来时「选择」按钮还在飞进来：最多等这么多轮
CARD_WAITS = 4              # 卡片、图标还没到位：最多等这么多轮
RELIC_WAITS = 6             # 三张遗物卡还在淡入（后两张只剩半透明轮廓）：最多等这么多轮，每轮 0.3 秒
SETTLE_PX = 3.0             # 三个「选择」按钮上下差这么多以内（1280×720 的像素）算卡片停稳了
SETTLE_WAITS = 8           # 最多等八轮动画，每轮 0.25 秒
# 1280 × 720 归一化坐标。193 张本机旧截图中每个按钮中心都在相应列。
CHOICE_X = (271.0, 641.0, 1011.0)


def choice_box(btns: list, index: int):
    """按原卡片列号定位，绝不能把剩下的按钮向左压缩编号。"""
    if type(index) is not int or index not in range(3):
        raise ValueError("无效的选项编号")
    columns = {}
    for box in btns:
        x, y, w, h = map(float, box)
        cx, cy = x + w / 2, y + h / 2
        col = min(range(3), key=lambda i: abs(CHOICE_X[i] - cx))
        if not (abs(CHOICE_X[col] - cx) <= 48 and 510 <= cy <= 680 and 0 < w < 320 and 0 < h <= 105):
            raise ValueError("按钮位置与三选一布局不符")
        if col in columns:
            raise ValueError("同一列检测到多个按钮")
        columns[col] = box
    if index in columns:
        return columns[index], False
    if len(columns) == 2:
        ys = [y+h/2 for x,y,w,h in columns.values()]
        if max(ys) - min(ys) <= SETTLE_PX:
            _, _, w, h = next(iter(columns.values()))
            return (CHOICE_X[index]-w/2, sum(ys)/2-h/2, w, h), True
    raise ValueError("目标按钮缺失，另两列未能同时定位")


def _target(ctx: Ctx, seen: Seen, btns: list, index: int):
    try:
        box, inferred = choice_box(btns, index)
    except (ValueError, TypeError) as exc:
        halt(ctx, seen, "choice_unlocated", f"{exc}，无法核对选项，未点击。")
    if inferred:
        ctx.log.say(f"      选择按钮有一列被遮住，已从另外两列核对第 {index + 1} 张卡的位置。")
        ctx.log.event("choice_column", column=index + 1)
    return box


def _buttons(ctx: Ctx, seen: Seen, what: str) -> list | None:
    """页面上的「选择」按钮。还没出来就等一等（返回 None）；等了几轮都没有就停。"""
    t = ctx.state.tmp
    btns = ctx.eyes.choose_buttons(seen.img)
    if btns:
        return btns
    t.choice_tries += 1
    if t.choice_tries > BUTTON_WAITS:
        halt(ctx, seen, "choice_no_button", f"「{what}」页面上没找到「选择」按钮，停下")
    ctx.keep_going()
    ctx.r.pause(0.6)
    return None


def _not_ready(ctx: Ctx) -> bool:
    """候选一个都没读出来：可能卡片还在飞进来。等一下再看（返回 True）；等够了就照现在读到的来。"""
    t = ctx.state.tmp
    if t.choice_tries >= CARD_WAITS:
        return False
    t.choice_tries += 1
    ctx.keep_going()
    ctx.r.pause(0.5)
    return True


def _settled(ctx: Ctx, btns: list) -> bool:
    """三张卡停稳了再读（2026-12-06 排查包 183019：三张卡一张接一张滑上来，第 3 张最后到——读的时候它还低一截，
    名字一个字也没读到；还有一次第 2 张的星星数成了 2 颗，跟读对了的名字「抗铁护甲」（★1）对不上）。
    名字、星星都按停稳以后的位置读：三个「选择」按钮跟着卡片走，不在一条线上、或者还不到三个，就等一下再看。
    这个预算按「道题」算——卡片读稳了就清零，不是整局共用一份。"""
    t = ctx.state.tmp
    if t.settle_tries >= SETTLE_WAITS:
        t.settle_tries = 0
        return True                                  # 等够了照现在的读，预算留给下一道题
    try:
        ys = [float(b[1]) + float(b[3]) / 2 for b in btns]
    except (TypeError, ValueError, IndexError):
        return True                                  # 不是框（自测里假的按钮）：不管
    if len(ys) >= 3 and max(ys) - min(ys) <= SETTLE_PX:
        t.settle_tries = 0
        return True
    t.settle_tries += 1
    ctx.keep_going()
    ctx.r.pause(0.25)
    return False


AGAIN = "上一下点了「选择」没成，照刚才选的再点一次（不重新判断）"


def _key(options: list[Any]) -> str:
    return json.dumps(options, ensure_ascii=False, sort_keys=True, default=str)


def _again(ctx: Ctx, kind: str, options: list[Any]) -> Choice | None:
    """上一下点「选择」页面一直没走（补发抬手也没走）：同一道题再见到时照上次选的再点，不重新判断
    （2026-12-08 排查包 132931：重新判断花了 17 秒，前两项只差 0.001 分，换成了另一个人）。"""
    last = ctx.state.tmp.stuck_pick
    if last is not None and last[0] == kind and last[1] == _key(options):
        return Choice(last[2], reason=AGAIN, seconds=0.0, by="默认")
    return None


def _after(ctx: Ctx, kind: str, options: list[Any], pick: int, res: str) -> bool:
    """点完「选择」以后：点成了返回 True（调用的地方接着记账）。
    页面一直没走（"stuck"）：先不记账（以前点完就记进名单，第二次判断时把没选上的人当成已经有了），记下选的第几个，下一眼照它再点。"""
    t = ctx.state.tmp
    if res == "stuck":
        t.stuck_pick = (kind, _key(options), pick)
        ctx.log.say(f"      这一下没点成（补发抬手以后页面还在）：先不记账，下一眼还点第 {pick + 1} 个，不重新判断。")
        ctx.log.event("choice_stuck", 种类=kind, 选=pick)
        return False
    t.stuck_pick = None
    if res == "changed":
        return False
    t.choice_tries = 0
    t.settle_tries = 0
    return True


def _record(ctx: Ctx, kind: str, options: list[Any], pick: int, ch: Any) -> None:
    ctx.log.event("choice", **events.choice(种类=kind, 层=ctx.state.area, 候选=options, 选=pick, 谁定的=ch.by, 模拟=ch.sims, 理由=ch.reason,
                                            耗时=ch.seconds))


def on_recruit(ctx: Ctx, seen: Seen) -> None:
    """角色加入奖励：三张卡各是谁，问判断模块招哪个。"""
    s = ctx.state
    btns = _buttons(ctx, seen, "角色加入奖励")
    if btns is None or not _settled(ctx, btns):
        return
    seats = ctx.eyes.recruits(seen.img)
    if all(seat.unit is None for seat in seats) and _not_ready(ctx):
        return
    cands = [seat.unit for seat in seats]
    ch = _again(ctx, "选人", cands) or ctx.judge.pick_unit(s, cands)
    pick = ch.index
    target = _target(ctx, seen, btns, pick)
    show = "、".join(ctx.eyes.names.name(u) if u is not None else "（没认出来）" for u in cands)
    who = ctx.eyes.names.name(cands[pick]) if pick < len(cands) and cands[pick] is not None else "没认出来的那个"
    ctx.log.say(f"      招募三选一：{show}。{ch.by}选第 {pick + 1} 个（{who}）。{ch.reason}")
    _record(ctx, "选人", cands, pick, ch)
    res = tap_wait(ctx, seen, target, f"选择第 {pick + 1} 个（{who}）", think=True)
    if _after(ctx, "选人", cands, pick, res) and pick < len(cands) and cands[pick] is not None:
        s.join(cands[pick])                      # 点成了才记进名单（认得出来的）；认不出来的等「角色加入」对话框再认一次


def on_item(ctx: Ctx, seen: Seen) -> None:
    """获得道具的机会：连结印记或者迷宫遗物，三选一。"""
    s, t = ctx.state, ctx.state.tmp
    btns = _buttons(ctx, seen, "获得道具的机会")
    if btns is None or not _settled(ctx, btns):
        return
    marks = ctx.eyes.marks(seen.img)
    if any(m is not None for m in marks):
        ch = _again(ctx, "印记", marks) or ctx.judge.pick_mark(s, marks)
        pick = ch.index
        target = _target(ctx, seen, btns, pick)
        what = marks[pick] if pick < len(marks) and marks[pick] else "没认出来的那个"
        ctx.log.say(f"      印记三选一：{'、'.join(m or '（没认出来）' for m in marks)}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
        chosen = (ch.ranking[0] if ch.ranking else {}).get("选谁") if ch.by == "判断模块" else None
        if chosen:
            ctx.log.say(f"      这个印记要自己选人的话，判断模块说选：{chosen}。")
        _record(ctx, "印记", marks, pick, ch)
        _after(ctx, "印记", marks, pick, tap_wait(ctx, seen, target, f"选择第 {pick + 1} 个（{what}）", think=True))
        return
    relics = ctx.eyes.relics(seen.img)
    if not getattr(ctx.eyes, "relic_cards_ready", True) and t.choice_tries < RELIC_WAITS:
        # 三张卡还没画全（入场动画没走完）：这时读出来的后两张「看不出几星」，「选遗物只选高星」会整体降级、随便挑一件。
        # 先等它画完再看，读出来的才算数（2026-12-10 真机：勾了高星却连挑两次低星装备）。
        t.choice_tries += 1
        ctx.keep_going()
        ctx.r.pause(0.3)
        return
    if all(r is None for r in relics) and _not_ready(ctx):
        return
    if any(not isinstance(r, int) for r in relics):          # 有名字没读出来的：读到过什么字、当时的画面都留下，好查
        ctx.log.event("relic_unread", reads=getattr(ctx.eyes, "relic_reads", None), relics=[r if not isinstance(r, int) else "ok" for r in relics])
        if not ctx.services.get("relic_unread_shot"):
            ctx.services["relic_unread_shot"] = True
            ctx.log.shot(seen.img, "relic_unread", png=True)
    ch = _again(ctx, "选遗物", relics)
    if ch is not None:
        pass
    elif getattr(ctx.opts, "high_star", False):           # 「选遗物奖励只选高星」：判断模块只在最高星的几件里挑
        ch = ctx.judge.pick_relic(s, relics, stars=getattr(ctx.eyes, "relic_stars", None), high_star=True)
    else:
        ch = ctx.judge.pick_relic(s, relics)
    pick = ch.index
    target = _target(ctx, seen, btns, pick)
    show = "、".join(relic_text(ctx, r) for r in relics)
    what = relic_text(ctx, relics[pick]) if pick < len(relics) else "？"
    ctx.log.say(f"      遗物三选一：{show}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
    _record(ctx, "选遗物", relics, pick, ch)
    res = tap_wait(ctx, seen, target, f"选择第 {pick + 1} 个（{what}）", think=True)
    if _after(ctx, "选遗物", relics, pick, res) and pick < len(relics) and relics[pick] is not None:
        s.gain_relic(relics[pick])               # 点成了当场记下；连系列都没认出来的记不了，之后地图上的遗物数会对不上、照少一件算


def relic_text(ctx: Ctx, relic: Any) -> str:
    """一件遗物给人看的写法。"""
    if relic is None:
        return "（没认出来）"
    if isinstance(relic, dict):
        return f"{relic.get('系列', '？')}系列 {relic.get('标记', '？')} 标记（名字没读出来）"
    row = ctx.eyes.relic_table.get(relic) if isinstance(getattr(ctx.eyes, "relic_table", None), dict) else None
    return str(row["名字"]) if row else f"遗物 {relic}"


PAGES = {
    "recruit_pick": Page(on_recruit, stage=INSIDE, same_limit=4),
    "relic_pick": Page(on_item, stage=INSIDE, same_limit=4),
}
