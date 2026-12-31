"""各子流程共用的几个小动作。"""
from __future__ import annotations

from typing import Any

from longniang_pcr.ops.layout import BOX, NBox
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.maze.loop import Ctx

BEAT = 0.35                 # 点完一下以后歇这么一小下（等动画）
RELEASE_WAIT = 4.0          # 补发抬手以后再等页面走这么久


def set_beat(seconds: float) -> float:
    """改「点完一下歇多久」。各子流程都是 from .common import BEAT 拿到的那一份，改本模块的不会跟着变，
    所以这里把已经 import 过去的那些模块里的 BEAT 一起换掉（竞速档用）。返回换之前的旧值。"""
    import sys
    global BEAT
    old, BEAT = BEAT, float(seconds)
    for name, mod in list(sys.modules.items()):
        if not name.startswith("longniang_pcr.") or mod is sys.modules[__name__]:
            continue
        if isinstance(getattr(mod, "BEAT", None), float):
            try:
                setattr(mod, "BEAT", float(seconds))
            except Exception:                    # 只读模块之类：那就不动它
                pass
    return old


def tap_wait(ctx: Ctx, seen: Seen, box: NBox, label: str, think: bool = False, timeout: float = 6.0,
             release: bool = True) -> str:
    """点一下，然后等这个页面消失（点击生效的标志）。画面已经变了没点成返回 "changed"。
    等够了页面还在：多半是抬手没送进游戏、游戏还当按着（2026-12-08 排查包 132931：宫子的「选择」一直按着，31 秒后重新判断换成秋乃，
    那一下又落在还按着的手指上，成了从宫子拖到秋乃，两个都没选上）。补发一次抬手（还按着就松开、等于点完；没按着什么也不做），再等一会儿；
    还是没走返回 "stuck"——调用的地方别当点成了记账。release=False：点了本来就还是这一页（比如换页签），不补。"""
    res = ctx.r.tap(seen, box, label, think)
    if res == "changed":
        return res
    if ctx.r.wait_leave(seen.page, timeout):
        return res
    if res == "tapped" and release:
        ctx.r.release(seen, label)
        if ctx.r.wait_leave(seen.page, RELEASE_WAIT):
            ctx.log.event("release_worked", page=seen.page, label=label)
            return res
        return "stuck"
    return res


def took(res: str) -> bool:
    """tap_wait 的结果：这一下算不算点成了（画面先变了没点、点了页面一直没走的都不算）。"""
    return res not in ("changed", "stuck")


def tap_key(ctx: Ctx, seen: Seen, key: str, label: str, **kw: Any) -> str:
    """点版面表里的一个按钮。"""
    return tap_wait(ctx, seen, BOX[key], label, **kw)


def halt(ctx: Ctx, seen: Seen, tag: str, why: str) -> None:
    """拿不准：存下这一帧，停下交给人。"""
    ctx.log.shot(seen.img, tag, png=True)
    ctx.log.event("halt", why=tag, page=seen.page)
    raise Halt(why)


def names(ctx: Ctx, units: list[int | None]) -> str:
    """一串角色编号 → 给人看的名字。"""
    book = ctx.eyes.names
    return "、".join(book.name(u) for u in units) or "（没有）"
