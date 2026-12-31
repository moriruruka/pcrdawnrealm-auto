"""小循环：看一眼 → 认出是哪个页面 → 交给那个页面的处理器做一步 → 再看。

流程不预设下一步该到哪，只看当前画面是什么，所以中途被打断（玩家自己点了几下、换日、掉线）以后能接着走。
这里不认识任何具体的页面：页面归哪个子流程管，由各子流程模块的 PAGES 表登记（见 table.py）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from longniang_pcr.maze import score as SC
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.runner import Halt, Runner, Seen
from longniang_pcr.maze.state import CONFIRMED, DEPARTED, INSIDE, LapResult, RunState

SAME_DEFAULT = 3            # 同一个页面上做了这么多步画面都没变就停（多半按钮是灰的，或者点的位置不对）


def _looks_different(a: Any, b: Any, floor: float = 2.0) -> bool:
    """两张画面差得够多（平均每个像素差 2 个色阶以上）。形状对不上也算差。"""
    try:
        if a is None or b is None or a.shape != b.shape:
            return True
        return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean()) > floor
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Ctx:
    """处理器拿到的全部东西：运行器、这一局的状态、选项、设置，和后面阶段接进来的判断模块。"""
    r: Runner
    state: RunState
    opts: RunOptions
    cfg: dict[str, Any]
    judge: Any = None                            # 判断模块（judge.Judge）：编队、选人、选遗物只问它
    eyes: Any = None                             # 从画面上读东西（maze.eyes.Eyes）
    recovery: Any = None                         # 挂机恢复（afk.Recovery）；None = 没开「换日 / 掉线后自己走回迷宫」
    services: dict[str, Any] = field(default_factory=dict)     # 公会成绩这类一次运行只开一份的东西
    fresh: bool = False                          # 处理器说「这一步画面没变是正常的」（比如在名单里翻页）：这一轮不计入原地不动
    came_from: str = ""                          # 上一步处理的是哪个页面（"" = 这一局的第一步）

    @property
    def log(self) -> Any:
        return self.r.log

    def keep_going(self) -> None:
        self.fresh = True


Handler = Callable[[Ctx, Seen], "LapResult | None"]


@dataclass(frozen=True)
class Page:
    """一个页面的登记：谁处理、一局走到哪一步以后才许碰它、原地最多做几步。"""
    handle: Handler
    stage: int = 0
    same_limit: int = SAME_DEFAULT


def mark_rejoin(ctx: Ctx) -> None:
    """挂机恢复开始往回走了（换日、连接出错、退回标题画面、闪退重启，哪种原因都一样），而这一局已经出发、还没结束：
    记下「正在走回这一局」——主页、冒险页才许点，回到迷宫首页点「出发」接着打，通行证张数不比（换日会多发一张）。
    以前只有「日期变更」那个页面记这一笔：一局打到一半掉线、闪退回到标题画面，走到主页就当成“没想到会到这里”停下了（2026-12-04 查出来的）。"""
    rec, s = ctx.recovery, ctx.state
    if rec is None or not getattr(rec, "recovering", False) or s.rejoin or s.ended or s.stage < DEPARTED:
        return
    s.rejoin, s.pass_unsure = True, True
    ctx.log.event("rejoin", stage=s.stage, why=getattr(rec, "why", ""))


def take_over(ctx: Ctx, seen: Seen, why: str) -> None:
    """勾了「接着打进行中的一局」、一开始画面就停在一局里面（地图、战斗结果、奖励这些页面）：从这里接手。
    前面走过的格子、手里的遗物和名单都没看到：区域按地图上的数字来，遗物照「现在的状况」重读，名单进了队伍编组再认，通行证不比。"""
    s = ctx.state
    s.stage, s.took_over, s.pass_unsure, s.mid_area = INSIDE, True, True, True
    s.history_unseen = True
    ctx.services.pop("pass_block", None)
    ctx.log.shot(seen.img, "takeover", png=True)
    ctx.log.say(f"      {why}")
    ctx.log.event("takeover", stage=s.stage, page=seen.page)
    ctx.keep_going()


class Loop:
    def __init__(self, ctx: Ctx, pages: dict[str, Page]):
        self.ctx, self.pages = ctx, pages

    def run(self) -> LapResult:
        ctx, r = self.ctx, self.ctx.r
        t0, last, same = time.time(), "", 0
        ctx.came_from = prev = ""
        while True:
            heal = getattr(ctx.judge, "heal_sim", None) if ctx.judge is not None else None
            if heal is not None:
                # 模拟程序跑久了会变钝（见 sim/simulator.py 的 HEAL_*）：走到这一步没人用它，正好换一个新的
                said = heal()
                if said:
                    ctx.log.say(f"      {said}")
            seen = r.observe()
            mark_rejoin(ctx)
            entry = self.pages.get(seen.page)
            if (entry is not None and ctx.state.stage < CONFIRMED <= entry.stage and getattr(ctx.opts, "resume", False)
                    and not ctx.state.rejoin):                # 接着打：上次在战斗结果、奖励这些页面上停的（2026-12-04 真机：停止键按在战斗中）
                take_over(ctx, seen, f"有一局正在进行中，画面停在「{seen.res.name}」上；这一次勾了「接着打进行中的一局」，从这里接手："
                                     "前面走过的格子我没看到，区域按地图上的数字来，名单进了队伍编组再认。")
            if entry is None or ctx.state.stage < entry.stage:
                # 2026-12-11：上一次是在「出发」途中被杀掉 / 手停的，重开时画面就停在这一屏（出发奖励 → 开局三人），
                # 状态还停在「没出发」，以前到这里直接停下交给人。出发奖励只是一张「拿到了什么」的弹窗，点掉它没有风险，
                # 所以自己点「关闭」接着走；后面的「角色选择」由 depart.py 按「接着打 / 重新出发」的规矩处理（最多点 3 次）。
                if seen.page == "dlg_depart_reward" and ctx.state.stage < CONFIRMED:
                    n = int(ctx.services.get("depart_reward_closed", 0)) + 1
                    ctx.services["depart_reward_closed"] = n
                    if n <= 3:
                        from longniang_pcr.ops.layout import BOX as _BOX
                        r.log.say("      画面停在「出发奖励」上（上一次是出发途中停的），点「关闭」接着走。")
                        r.log.event("depart_reward_retry", times=n, stage=ctx.state.stage)
                        r.tap(seen, _BOX["depart_reward.close"], "关闭（出发奖励）")
                        r.wait_leave(seen.page, 6.0)
                        ctx.keep_going()
                        continue
                r.log.shot(seen.img, f"unexpected_{seen.page}", png=True)
                r.log.event("halt", why="unexpected", page=seen.page, stage=ctx.state.stage)
                raise Halt(f"这一步没想到会出现「{seen.res.name}」，停下")
            same = same + 1 if seen.page == last else 1
            last = seen.page
            if same > entry.same_limit:
                if getattr(r, "alt_rescues", 0) < 3 and hasattr(r.dev, "screenshot_alt"):
                    # 先怀疑「窗口截图卡住了」：同一个页面上做了这么多步画面一点没变，多半是截图给的一直是旧画面
                    # （2026-12-08 真机：角色加入奖励页上点了 4 下，窗口截图始终是那张，实际画面早就回到地图了）
                    r.alt_rescues = getattr(r, "alt_rescues", 0) + 1
                    alt = None
                    try:
                        alt = r.look_alt()
                    except Exception:  # noqa: BLE001 —— 换个路截不到就算了，照旧停
                        alt = None
                    if alt is not None and _looks_different(seen.img, alt.img):
                        switched = False
                        try:
                            switched = r.dev.use_alt_capture()
                        except Exception:  # noqa: BLE001
                            switched = False
                        if switched:
                            r._drop_prefetch()
                            r._window_unavailable()
                        else:
                            r.alt_at = r.alt_try = time.time()
                        r.log.say(f"      窗口截图一直给同一张旧画面（看着还停在「{seen.res.name}」），换 ADB 截图一看其实是「{alt.res.name}」，接着跑。")
                        r.log.event("capture_alt", what="switch", stuck=seen.page, now=alt.page, switched=switched)
                        same, last = 0, ""
                        continue
                r.log.shot(seen.img, f"stuck_{seen.page}", png=True)
                r.log.event("halt", why="same_page", page=seen.page, steps=same - 1)
                raise Halt(f"在「{seen.res.name}」上做了 {same - 1} 步画面都没变（按钮可能是灰的，或者这个页面处理得不对），停下")
            ctx.fresh = False
            ctx.came_from, prev = prev, seen.page
            result = entry.handle(ctx, seen)
            if ctx.fresh:
                last, same = "", 0
            if result is not None:
                result.seconds = round(time.time() - t0, 1)
                result.state = ctx.state.snapshot()
                # eff：这局的产出折算成「每小时多少分」（2026-12-10 加）。挑分数线、比两种打法靠它，别看单局分数。
                # 撤退重打的局实际产出是 0（结算没奖励），所以 eff 按「过关才计分」算，另外把「这局若是过关的产出」也记上。
                earned = result.score if result.cleared else 0
                st = ctx.state
                if result.cleared:
                    end_kind = "cleared"
                elif result.abort:
                    end_kind = "abort_early"
                elif result.hold:
                    end_kind = "hold"
                elif st.settled == "redo":
                    end_kind = "redo"
                elif result.restart:
                    end_kind = "restart"
                else:
                    end_kind = "stop"
                # 2026-12-10 neon 复核：单局 eff 的均值 ≠ 真实每小时产出（E[R/T] ≠ E[R]/E[T]；
                # 撤退局按 0 分算时，0/5min 和 0/25min 一样是 0，早撤省下的时间在均值里完全消失）。
                # 所以这里除了 eff，还把可加的原始量 earned / seconds / end_kind 记下来，汇总时按 Σearned/Σseconds 算。
                r.log.event("lap_end", ok=result.ok, cleared=result.cleared, at_final=result.at_final, restart=result.restart,
                            hold=result.hold, abort=result.abort, end_kind=end_kind, end_area=st.area,
                            why=result.why, seconds=result.seconds, score=result.score, earned=earned,
                            eff=SC.per_hour(earned, result.seconds), eff_if_cleared=SC.per_hour(result.score, result.seconds),
                            pre=getattr(r, "pre_used", 0), alt=getattr(r, "alt_rescues", 0))
                return result
