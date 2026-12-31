"""子流程：结算。最终首领打完以后的 RESULT 和宝箱开封结果。

走到这里说明这一局打通了（用掉 1 张通行证）。宝箱开出来的遗物只在读得出名字时记一笔（这一局已经结束，只是留个记录）。
"""
from __future__ import annotations

from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import BEAT, halt, tap_key
from longniang_pcr.maze.depart import note_relics
from longniang_pcr.maze.loop import Ctx, Page

CHEST_TAPS = 4


def on_result(ctx: Ctx, seen: Seen) -> None:
    """RESULT：先是「下一步」，分数数完以后是「关闭」。按钮没出来的时候不点。"""
    s = ctx.state
    s.cleared = True
    btn = ctx.eyes.result_button(seen.img)
    if btn is None:
        ctx.keep_going()
        ctx.r.wait_leave(seen.page, 3.0)
        return
    if btn == "close":
        ctx.log.shot(seen.img, "result_final", png=True)      # 最后的分数页留一张原图
        got = ctx.eyes.result_score(seen.img)
        if got is not None and got != s.actual_score:
            s.actual_score = got
            ctx.log.say(f"      结算页读到的实际得分：{got:,}（之前估的是 {s.final_score:,}）" if s.final_score is not None
                        else f"      结算页读到的实际得分：{got:,}（这一局接手时不估分，用实际得分）")
            ctx.log.event("result_score", score=got, predicted=s.final_score)
    tap_key(ctx, seen, "result.btn", "关闭（结算）" if btn == "close" else "下一步（结算）")


def on_chest(ctx: Ctx, seen: Seen) -> None:
    """宝箱开封结果：宝箱一开始是盖着的，点一下翻开，翻开以后才有「确认」。"""
    s = ctx.state
    s.cleared = True
    if ctx.eyes.chest_open(seen.img):
        ctx.log.shot(seen.img, "chest_result", png=True)
        note_relics(ctx, ctx.eyes.relic_names_in(seen.img) or [])
        tap_key(ctx, seen, "chest.ok", "确认（宝箱开封结果）")
        ctx.services.pop("chest_taps", None)
        return
    n = ctx.services["chest_taps"] = ctx.services.get("chest_taps", 0) + 1
    if n > CHEST_TAPS:
        halt(ctx, seen, "chest_stuck", f"宝箱开封结果点了 {CHEST_TAPS} 次还没出现「确认」，停下")
    ctx.keep_going()
    ctx.r.tap(seen, BOX["chest.open"], "点一下翻开宝箱")
    ctx.r.pause(1.2 + BEAT)


PAGES = {
    "result": Page(on_result, stage=INSIDE, same_limit=8),
    "dlg_chest_result": Page(on_chest, stage=INSIDE, same_limit=6),
}
