"""子流程：地图和走格子。读地图上的数、开局看两只首领、进新区域先看全图排路线、按路线点下一格、移动确认、撤退。

寻路只有一种（route.best_route：整层得分期望最高的路）。勾了的重开选项是路线的硬条件，不满足才撤退重开。
最终首领跟前：没勾「打掉最终首领并结算」就停下交给玩家；勾了看分数线，到了才打。撤退只走「撤退（无报酬）」。
"""
from __future__ import annotations

from longniang_pcr.ui import console
from longniang_pcr.maze import events
from longniang_pcr.maze.survey import Survey
from longniang_pcr.ops.layout import BOX
from longniang_pcr.maze.route import AreaMap, KIND_NAMES, Need, Route, best_route, row_name, tile_values
from longniang_pcr import paths
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.maze import score as SC, scoreplan
from longniang_pcr.maze.score import score_if_cleared
from longniang_pcr.maze.state import CONFIRMED, INSIDE, Fight, LapResult
from longniang_pcr.ops.vision.routes import EDGE_THR
from longniang_pcr.ops.vision import tiles as TL
from longniang_pcr.maze import status, team
from longniang_pcr.maze.common import halt, tap_key, tap_wait, took
from longniang_pcr.maze.loop import Ctx, Page

STILL_WALKING = ("", "map", "dlg_move")     # 上一步还在这几个页面上 = 人物还在往格子上走，内容没弹出来
ARRIVE_WAITS = 4            # 确认移动后最多等这么多轮，格子的内容还没弹出来就当这一格处理完了
IDLE_LIMIT = 6              # 地图上连着这么多次没看到发光的格子就停
GLOW_SEARCHES = 2           # 停之前拖地图去找发光的格子，最多找几回
GLOW_RIGHT, GLOW_LEFT = 4, 6    # 找一回：先一列一列往右拖（看左边，人物一般在左边）几次，再一列一列往左拖几次
ROW_SNAP = 12               # 发光格子的行高和看全图时记的差这么多以内，算同一行
MARKS_WANTED = 2            # 「第一层没有双角色格就重开」：要踩到几个印记格
EXTREMES_WANTED = 2         # 「第四层没有双极难就重开」：要踩到几个极难
BATTLE_KINDS = ("normal", "extreme", "boss")
MOVE_NAMES = {"normal": "战斗格子（普通）", "extreme": "战斗格子（极难）", "mark": "连结印记格子", "relic": "迷宫遗物格子",
              "event": "事件格子", "shop": "商店格子", "boss": "首领格子"}


def _no_ticket(ctx: Ctx, seen: Seen) -> bool:
    """勾了「无票就停下」时要看的第三条：这一局结算拿不到奖励。
    出发前读到 0 张就一定是；接手的一局（张数没读到、或者读不准）只能看地图右下角的「返回（有报酬）」灰没灰。"""
    if not getattr(ctx.opts, "no_ticket_stop", False):
        return False
    s = ctx.state
    if s.passes_before is not None and s.passes_before <= 0:
        return True
    if s.passes_before is None or s.pass_unsure:
        return ctx.eyes.back_disabled(seen.img) is True
    return False


def _ceiling_note(ctx: Ctx) -> None:
    """刚进一层：按平均产出估这局最后能到多少分，记一条 ceiling 事件。
    `abort_early` 默认 observe（只算、只记、一个动作都不改）；on 时按 `abort_rule` 选判据撤退重开：
      prob（默认）= 达标概率 < abort_p（默认 6%）就撤，废局普遍落在低分区、达标局多在高分区；
      ub         = 乐观上界（估分 + 2.18σ）都不到分数线才撤（很少误撤，但也不救急）。
    可撤的层由 maze.abort_area_min / abort_area_max 限（默认只在第 5 层入口：第 4、5 层再撤等于整局白跑）。
    估分的系数见 score.AREA_GAIN。

    概率的口径：投影存在按层的系统偏差（见 score.RESID），先扣掉每层均值得到 Ŷ，
    再用 Student t 的预测分布算「这局能到分数线」的概率 p。
    门槛的来历：站在第 5 层入口剩约 6 分钟，重开一局平均约 60 分钟才拿到达标局，
    两者相等时 p ≈ 6/60 = 10%；默认取更早撤的那一端（6%），留出余量。"""
    s, o, cfg = ctx.state, ctx.opts, ctx.cfg["maze"]
    mode = str(getattr(o, "abort_early", "off") or "off")
    rule = str(getattr(o, "abort_rule", "prob") or "prob")
    if mode == "off" or s.history_unseen:          # 中途接手的估不准（接手前的普通/极难战看不到），不算
        return
    if s.area == 5 and scoreplan.enabled(s, o, cfg):
        ctx.log.say("      先走完第五层的可变格，再按实际收获、金币和剩余路线估分。")
        return
    c, rl = s.hud.chars, s.hud.relics
    if c is None or rl is None:
        return
    n, e = s.moves.count("normal"), s.moves.count("extreme")
    proj = SC.project(c, rl, n, e, s.area)
    lower = SC.lower_bound(c, rl, n, e, s.area)      # 悲观测算（扣掉历来的高估、留 t 区间）
    upper = SC.ceiling(c, rl, n, e, s.area)          # 乐观上界（估分 + 2.18 个标准差），「ub」判据用它
    want = int(o.settle or 0)
    p = SC.p_clear(c, rl, n, e, s.area, want)
    p_abort = float(cfg.get("abort_p", 0.06))
    moves = len(s.moves)
    s.ceil_trace.append({"area": s.area, "moves": moves, "proj": proj, "lower": lower, "p": round(p, 4), "want": want})
    ctx.log.event("ceiling", area=s.area, moves=moves, chars=c, relics=rl, normal=n, extreme=e,
                  coins=s.hud.coins, proj=proj, lower=lower, upper=upper, p=round(p, 4), want=want,
                  p_abort=p_abort, mode=mode, rule=rule)
    ctx.log.say(f"      估一下：照现在的进度，这局最后大约 {proj:,} 分（扣掉历来的高估，悲观 {lower:,}）"
                + (f"，到 {want:,} 分的把握约 {p * 100:.0f}%" if want else "") + "。")
    if mode != "on" or s.retreat or (scoreplan.enabled(s, o, cfg) and not o.spend):
        return
    a_min = int(cfg.get("abort_area_min", 5) or 5)
    a_max = int(cfg.get("abort_area_max", 5) or 5)
    if s.area < max(2, a_min) or s.area > a_max:
        # 区域 1 入口还没看到这一层的图，估分是个常数；在这里撤等于每局开局就撤，一定要挡掉。
        # 从跑过的对局看：区域 2~4 入口的估分重叠严重（同一个分数段里既有到不了线的局、也有能结算的局），
        # 只有「区域 5 入口」的把握能明显分开两者。所以默认只在那里撤。
        return
    if not want:
        return
    # 两种判据（用户 2026-12-11 要的，界面上可选）：
    #   prob = 达标概率低于 abort_p（默认，实测有分辨力：废局 4%~29%、达标局 76%）
    #   ub   = 连乐观上界 upper（估分 + 2.18σ）都不到分数线（只在铁定废的局触发，几乎不误伤，但救不回 50,000 这种）
    if rule == "ub":
        # 上界判据：乐观上界（估分 + 2.18σ）都不到分数线才撤。等价于「达标概率 < 2.5%」，
        # 只在铁定废的局触发（实测一天下来几乎不触发），不误伤，但也救不回「估分刚差一点」的局。
        if upper >= want:
            return
        why = (f"照现在的进度，这局再乐观也只有 {upper:,} 分，到不了 {want:,}"
               f"（估分 {proj:,}、悲观 {lower:,}）：第 {s.area} 层入口就撤，省得白跑到底")
    else:
        if p >= p_abort:
            return
        why = (f"照现在的进度，这局到 {want:,} 分的把握只有 {p * 100:.0f}%"
               f"（大约 {proj:,}、悲观 {lower:,}）：第 {s.area} 层入口就撤，省得白跑到底")
    ctx.log.say(f"      {why}。")
    ctx.log.event("abort_early", area=s.area, proj=proj, lower=lower, upper=upper, p=round(p, 4), p_abort=p_abort,
                  want=want, rule=rule)
    s.want_retreat(why, restart=True)
    s.aborted = True                             # 让 session 把它算进「早撤」预算，不占普通重开次数


# ---------------------------------------------------------------- 地图
def on_map(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, r, t = ctx.state, ctx.r, ctx.state.tmp
    if s.stage < CONFIRMED:
        return _found_running_lap(ctx, seen)
    if s.ended:                                  # 已经点了撤退 / 结算：等画面自己走
        r.wait_leave(seen.page, 20.0)
        return None
    if s.rejoin and s.stage >= INSIDE:           # 换日 / 掉线 / 闪退以后走回来了：回到了原来那一局的地图上
        s.rejoin, s.rejoin_taps = False, 0
        if ctx.recovery is not None and ctx.recovery.recovering:
            ctx.recovery.done("地图（原来那一局）")
    if s.stage < INSIDE:                         # 开局三人的对话框弹出来之前，地图会先露一下
        r.wait_leave(seen.page, 4.0)
        return None
    if t.arriving and ctx.came_from not in STILL_WALKING:
        t.arriving = False                       # 这一格的内容已经弹出来处理过了（是从别的页面回到地图的），不用再等
    if t.arriving and not _arrived(ctx, seen):
        return None
    view = ctx.eyes.map_view(seen.img)
    rc = view.reachable
    r.log.event("tiles", area=view.area, reachable=[[x.x, x.ly, x.label] for x in rc], total=len(view.tiles))
    entered = False
    if view.area and view.area != s.area and rc:
        s.enter_area(view.area)
        console.progress(area=s.area)
        entered = True
    if rc:                                       # 有发光的格子 = 这一格的内容处理完了，数字是稳定的
        _read_hud(ctx, seen)
        if entered:                              # 进新的一层：记一条估分（默认只记，不改动作）
            # 2026-12-10 neon 复核指出：这一段原来放在 _read_hud 之前，读到的是上一层最后一格之前的旧 HUD
            # （区域 3 的首领会给 +2 角色 +1 遗物 = 800 分，全被漏掉），采出来的 ceiling 会系统性偏低。必须放在读 HUD 之后。
            _ceiling_note(ctx)
        t.fresh_relics.clear()
        if not s.retreat and _no_ticket(ctx, seen):   # 勾了「无票就停下」：这一局结算不到奖励，早点退出去重开
            why = "通行证 0 张：按你勾的「无通行证不打并停止」，撤退回地图外面"
            ctx.log.say(f"      {why}。")
            ctx.log.event("passes_short", decision="retreat", where="map")
            s.want_retreat(why, restart=False)
            s.stop_all = True
            return None
    # 首层的双印记判定只用地图。留下的局走第一步前仍会读遗物清单、侦察首领。
    if (rc and view.area == s.area == 1 and s.area_map is None and ctx.opts.marks1
            and not s.moves and not s.took_over and not s.retreat and not r.step_mode):
        _survey(ctx, seen, rc)
        ctx.keep_going()
        return None
    if rc and not s.retreat and status.needed(ctx):
        status.open_from_map(ctx, seen)
        return None
    if rc and t.scout_step < 2 and not s.retreat and _wants_scout(ctx) and _scout(ctx, seen):
        return None
    if (rc and s.area == 5 and not s.retreat and s.settled != "fight"
            and any(x.label == "boss" or _next_kind(ctx, x) == "boss" for x in rc)):
        held = _final_gate(ctx, seen)
        if held is not None:
            return held
    if s.area_map is None and rc and view.area and not s.retreat:
        team.pre_boss(ctx)                       # 借扫图的空挡预计算，地图尚未读完时没有可用的尾段估分。
        _survey(ctx, seen, rc)
        ctx.keep_going()
        return None
    if s.retreat:
        # 看全图期间没踩格，发光列只是被拖出了屏幕。重新读到同层和撤退按钮才省去等人物的时间。
        at_end = ctx.services.pop("survey_refund", None)
        verified = (at_end == (s.area, len(s.moves)) and s.restart and not t.arriving
                    and ctx.came_from == "map" and view.area == s.area
                    and "map_retreat" in seen.res.hits and not seen.res.busy)
        _retreat(ctx, seen, bool(rc) or verified)
        return None
    if not rc:                                   # 格子内容还没弹出来 / 镜头还在动：等一等
        t.map_idle += 1
        if t.map_idle > IDLE_LIMIT:
            if t.glow_search < GLOW_SEARCHES:        # 多半是地图被拖走了（量拖动量时跟丢、或者有人拖过）：拖地图去找
                t.glow_search += 1
                if _find_glow(ctx, seen):
                    t.map_idle = 0
                    ctx.keep_going()
                    return None
            halt(ctx, seen, "map_no_glow", "地图上一直没看到发光（能走）的格子。如果地图被拖动过，请拖回人物所在的位置再试")
        r.wait_leave(seen.page, 3.0)
        ctx.keep_going()
        return None
    t.map_idle = 0
    if t.pending_ly is not None and ctx.came_from not in STILL_WALKING and s.area_map is not None:
        _implicit_step(ctx)
    _maybe_pause(ctx, seen)
    tile = _choose_tile(ctx, rc)
    if tile is None:
        return None
    if _late_check(ctx):
        return None
    team.pre_boss(ctx)                           # 确认要继续走后，再用当前局面预计算首领。
    if _next_kind(ctx, tile) == "mark":          # 下一格是连结印记格子：后台先把五个属性的印记算好，到了直接选
        team.pre_marks(ctx)
    r.log.say(f"      能走的格子有 {len(rc)} 个（{'、'.join(x.row_name + ':' + KIND_NAMES.get(x.label, '？') for x in rc)}）"
              + (f"；按路线走{tile.row_name}边，后面是 {s.route.text()}" if s.route and s.route.path else ""))
    t.pending_event = False
    t.pending_ly, t.pending_kind = tile.ly, tile.label
    t.pending_fight, t.pending_move = s.fight, None
    if not took(tap_wait(ctx, seen, tile.tap_box, f"第 {len(s.moves) + 1} 格：{tile.row_name}边那格（{KIND_NAMES.get(tile.label, '？')}）", think=True)):
        # 没点成（点之前画面已经变了，或者点了一直没弹确认）：这一格不算「点了」，回到地图时也就不会当成「没弹确认就进去了」记一步
        # （2026-12-07 排查包 185347：印记格拿完印记，地图先露一下、人物脚下那格还亮着，点它之前弹出了「角色加入」；
        #  以前这里还记着「点了这一格」，关掉「角色加入」回到地图就多记了一步，往后差一列，当成「走不到尽头」撤退了）
        t.pending_ly, t.pending_kind = None, None
        t.pending_fight, t.pending_move = None, None
    return None


def _known_rules(ctx: Ctx) -> bool:
    sim = getattr(getattr(ctx, "judge", None), "sim", None)
    version = getattr(sim, "verified_maze_version", "")
    return bool(version and getattr(sim, "ready", False) and version == getattr(getattr(sim, "status", None), "cn_version", None)
                and ctx.cfg["maze"].get("difficulty", 5) == 5)


def _late_check(ctx: Ctx) -> bool:
    """真走过可变格再算。要求标准结构、两店定价和两帧 HUD 对账。达标概率只作参考。"""
    s, opts, cfg = ctx.state, ctx.opts, ctx.cfg["maze"]
    ctx.services.pop("score_shop_entry", None)
    mode = getattr(opts, "abort_early", "off")
    if (s.area != 5 or s.retreat or mode not in ("on", "observe") or not opts.settle
            or not scoreplan.enabled(s, opts, cfg) or not s.area_map or not s.route):
        return False
    svc = ctx.services
    observed = svc.pop("score_observed", None)
    info = scoreplan.on_route(s, s.route, opts.settle)
    if not info:
        svc.pop("score_confirm", None)
        return False
    sig = (s.hud.chars, s.hud.relics, s.hud.coins)
    key = (len(s.moves), sig)
    if observed != sig:
        svc.pop("score_confirm", None)
        return False
    layout = s.area_map
    def kinds(col):
        return {layout.kind(col, ly) for ly in layout.shown(col, EDGE_THR)}

    factor = svc.get("shop_factor")
    secure = (layout.complete and layout.last == 7 and
              all(kinds(i) == {kind} for i, kind in ((4, "relic"), (6, "shop"), (7, "boss"))) and
              all({"extreme"} <= kinds(i) <= {"extreme", "normal"} for i in (3, 5)) and
              {3, 4} <= svc.get("score_prices", set()) and not svc.get("changed_shop") and
              {(0, 300), (1, 600)} <= svc.get("score_refresh", set()) and
              factor is not None and abs(factor - scoreplan.RATE) <= .002 and
              s.hud.chars == len(s.roster)+s.unknown_joins and s.hud.relics == len(s.relics))
    redo = secure and scoreplan.can_abort_fifth(opts, cfg) and info.upper < opts.settle
    if svc.get("score_last") != key:
        svc["score_last"] = key
        ctx.log.event("score_forecast", area=5, col=s.col, want=opts.settle,
                      coins=s.hud.coins, chars=s.hud.chars, relics=s.hud.relics, secure=secure,
                      mode=mode, policy=opts.score_mode, **vars(info))
        if s.col == 2 or s.col == 5 or redo:
            ctx.log.say(f"      第五层已走 {s.col} 格，手上 {s.hud.coins:,} 金币。"
                        f"按剩余路线模型估分约 {info.mean:,}，最低价全出时最高 {info.upper:,}。")
    if not redo:
        svc.pop("score_confirm", None)
        # 离开地图后 HUD 不再随购买同步。在进店前复读，锁定能与店内每笔付款核对的本金。
        if (secure and s.col == 5 and opts.score_mode == "steady" and not ctx.r.step_mode and _known_rules(ctx)
                and (mode == "observe" or scoreplan.can_abort_fifth(opts, cfg))
                and info.base + scoreplan.optimistic(info.budget, ((3, 3, 3),) * 3) < opts.settle):
            check = ctx.r.look()
            if check.page != "map":
                return True
            fresh = ctx.eyes.hud(check.img)
            if tuple(fresh.get(k) for k in ("chars", "relics", "coins")) == sig:
                svc["score_shop_entry"] = scoreplan.ShopEntry(tuple(s.moves), *sig, info.base)
        return False
    if svc.get("score_confirm") != key:
        svc["score_confirm"] = key
        ctx.r.pause(.35)
        return True
    why = (f"第五层分数复核，按咲恋店最低价和剩余战斗最高收入估算，"
           f"上限 {info.upper:,} 低于结算线 {opts.settle:,}，撤退重开")
    ctx.log.say("      " + why)
    ctx.log.event("abort_early", area=5, col=s.col, rule="shop_limit", want=opts.settle,
                  proj=info.mean, upper=info.upper, coins=s.hud.coins)
    s.want_retreat(why, restart=True)
    s.aborted = True
    return True


def _next_kind(ctx: Ctx, tile) -> str | None:
    """要走的这一格是什么格子：发光格子的图标认得出就照它；认不出（只知道是「非战斗」）就照看全图时记下的。"""
    if tile.kind:
        return tile.kind
    s, m = ctx.state, ctx.state.area_map
    if m is None:
        return None
    known = sorted(m.rows.get(s.col + 1, {}))
    near = min(known, key=lambda y: abs(y - tile.ly), default=None)
    return m.kind(s.col + 1, near) if near is not None and abs(near - tile.ly) <= ROW_SNAP else None


def _find_glow(ctx: Ctx, seen: Seen) -> bool:
    """地图上一直没看到发光（能走）的格子：多半是地图被拖走了。一列一列往右拖（看左边，人物一般在左边），
    拖到头还没有就一列一列往左拖。看到发光的格子就停，返回 True（2026-12-04 真机：区域 2 看全图时量错了拖动量，人物被拖出画面）。"""
    r = ctx.r
    rng = r.human.rng
    r.log.say("      地图上一直没看到发光的格子：可能地图被拖走了，一列一列拖着找。")
    cur = seen
    for dist in [-float(TL.COL_DX)] * GLOW_RIGHT + [float(TL.COL_DX)] * GLOW_LEFT:     # 正数 = 往左拖（看右边）
        d = abs(dist)
        sx = rng.uniform(max(d + 90.0, 760.0), 1190.0) if dist > 0 else rng.uniform(90.0, min(1190.0 - d, 520.0))
        sy = rng.uniform(325.0, 480.0)
        res = r.swipe(cur, (sx, sy), (sx - dist, sy + rng.uniform(-20.0, 20.0)), "拖动地图找发光（能走）的格子",
                      duration=max(1.0, d / 400.0), hold_end=0.4)
        if res in ("changed", "manual"):
            return False
        r.pause(0.8)
        cur = r.look()
        if cur.page != "map":
            return False
        if ctx.eyes.map_view(cur.img).reachable:
            r.log.say("      发光的格子回到画面里了，接着走。")
            r.log.event("glow_found", drags=ctx.state.tmp.glow_search)
            return True
    return False


def _maybe_pause(ctx: Ctx, seen: Seen) -> None:
    """测试用的「回到地图就停」（选项 pause，只在测试版起作用）：1、3 = 这次运行打完一场战斗以后、第一次回到地图就停；
    2 = 一到地图就停。停在这里时这一格的内容都处理完了，下一格还没点，接着打（勾「接着打进行中的一局」）从这里继续。
    3 另外在每场「战斗开始」之前等你回答（见 team._hold_before_start）。"""
    want = int(getattr(ctx.opts, "pause", 0) or 0)
    if not want or not paths.devmode():
        return
    fought = int(ctx.services.get("battles_this_run", 0))
    if want in (1, 3) and fought < 1:
        return
    ctx.log.shot(seen.img, "pause_map", png=True)
    raise Stopped(f"测试用的「回到地图就停」：{'这次打了 ' + str(fought) + ' 场，' if fought else ''}停在地图上，下一格还没点")


def _found_running_lap(ctx: Ctx, seen: Seen) -> None:
    """点了「出发」直接到了地图（或者游戏本来就停在地图上）：有一局正在进行中。勾了「接着打进行中的一局」才接手。"""
    s = ctx.state
    if not ctx.opts.resume and not s.rejoin:     # rejoin：自己这一局，确认过公会、还没选完开局三人就被换日 / 掉线打断了
        raise Halt("游戏里有一局正在进行中。这一次没有勾「接着打进行中的一局」，所以不动它，停下")
    s.stage, s.took_over, s.pass_unsure, s.mid_area = INSIDE, True, True, True
    ctx.services.pop("pass_block", None)
    ctx.log.shot(seen.img, "takeover", png=True)
    if ctx.opts.resume:
        s.history_unseen = True                  # 中途接手：前面打了几场看不到，到最终首领跟前不估分
        ctx.log.say("      有一局正在进行中，这一次勾了「接着打进行中的一局」，从这里接手：前面走过的格子我没看到，区域按地图上的数字来，名单进了队伍编组再认。")
    else:
        ctx.log.say("      走回来以后点「出发」直接回到了原来那一局的地图（被打断时开局三人还没选完，选了谁我没看到）：照接手的一局处理，名单进了队伍编组再认。")
    ctx.log.event("takeover", stage=s.stage)
    ctx.keep_going()


def _arrived(ctx: Ctx, seen: Seen) -> bool:
    """确认移动后人物走过去的那一两秒里地图还露着：什么都不点，等这一格的内容弹出来。返回 True = 不等了。"""
    t = ctx.state.tmp
    t.arrive_wait += 1
    if t.arrive_wait <= ARRIVE_WAITS:
        ctx.r.wait_leave(seen.page, 3.0)
        ctx.keep_going()
        return False
    ctx.log.say("      走到格子上以后一直没弹出内容，按「这一格已经处理完」继续。")
    ctx.log.event("arrive_timeout", moves=len(ctx.state.moves))
    t.arriving = False
    return True


def _read_hud(ctx: Ctx, seen: Seen) -> None:
    """读地图上的四个数。角色、遗物、宝箱一局里只增不减：读到比上次小的不信。读完和名单、遗物两张清单对一次账。"""
    s = ctx.state
    old = dict(chars=s.hud.chars, relics=s.hud.relics, chests=s.hud.chests, coins=s.hud.coins)
    new = dict(old)
    observed = ctx.eyes.hud(seen.img)
    if s.area == 5:
        ctx.services["score_observed"] = tuple(observed.get(k) for k in ("chars", "relics", "coins"))
    for k, v in observed.items():
        if v is None or (k != "coins" and new[k] is not None and v < new[k]):
            continue
        new[k] = v
    if new == old:
        return
    s.hud.chars, s.hud.relics, s.hud.chests, s.hud.coins = new["chars"], new["relics"], new["chests"], new["coins"]
    ctx.log.event("hud", **new, moves=len(s.moves))
    if not s.check_counts():
        # 对不上：人数以地图上的数为准（认不出的人不上场，只影响按人数算的遗物）；遗物少记的那几件判断模块当作没有（偏保守）。
        # 事件一次加入四人时，「角色加入」只能看到前三行。快速编队不会重读整份名单。
        if not s.took_over:
            ctx.log.event("desync", roster=len(s.roster), unknown=s.unknown_joins, relics=len(s.relics), hud=new)
        if s.hud.chars is not None and s.hud.chars >= len(s.roster):
            if not s.took_over and not s.unknown_joins and observed.get("chars") == len(s.roster) + 1:
                ctx.services["missing_join"] = True
            s.unknown_joins = s.hud.chars - len(s.roster)


# ---------------------------------------------------------------- 开局看首领
def _wants_scout(ctx: Ctx) -> bool:
    """要不要点进度条上的首领图标看首领：新开的一局在区域 1 第一步之前看；接手的一局没看过，在哪个区域接手都补看
    （2026-12-02 真机：接手的一局走到首领跟前，页面上认不出是谁、开局又没看过，只能停下）。"""
    s, t = ctx.state, ctx.state.tmp
    if not s.took_over:
        return s.area == 1 and not s.moves
    if t.scout_step == 0 and s.area > 3:         # 区域 3 的首领已经过去了，只看最终首领
        t.scout_step = 1
    return not s.bosses[t.scout_step]


def _scout(ctx: Ctx, seen: Seen) -> bool:
    """刚到区域 1 的地图：点进度条上的首领图标看这一局的两只首领。返回 True = 这一步点了图标。"""
    t = ctx.state.tmp
    which = "区域 3 首领" if t.scout_step == 0 else "最终首领"
    if t.scout_wait:                             # 上一下点了图标，结果还在地图上：没点开
        t.scout_miss += 1
        t.scout_wait = False
    if not ctx.eyes.boss_icon(seen.img, t.scout_step) or t.scout_miss >= 2:
        ctx.log.say(f"      进度条上没找到{which}的图标（或者点了两次都没打开）：这一局不看首领了，照常走。")
        ctx.log.event("scout_skip", step=t.scout_step, miss=t.scout_miss)
        t.scout_step = 2
        return False
    t.scout_wait = True
    tap_key(ctx, seen, f"map.boss{t.scout_step + 1}", f"进度条上的首领图标（看这一局的{which}是谁）", timeout=4.0)
    ctx.keep_going()
    return True


def on_monster(ctx: Ctx, seen: Seen) -> None:
    """「魔物详情」：开局看首领时读一下名字，然后关掉。"""
    s, t = ctx.state, ctx.state.tmp
    if t.scout_wait and t.scout_step < 2:
        got = ctx.eyes.monster(seen.img)
        which = "区域 3 首领" if t.scout_step == 0 else "最终首领"
        s.bosses[t.scout_step] = got["name"]
        if got["name"]:
            ctx.log.say(f"      这一局的{which}：{got['name']}。")
        else:
            ctx.log.shot(seen.img, "boss_unknown", png=True)
            ctx.log.say(f"      这一局的{which}没认出来（读到的字：{got.get('text') or '没读出来'}），画面已存下来。")
        ctx.log.event("scout", which=t.scout_step, name=got["name"], text=got.get("text", ""))
        t.scout_wait, t.scout_miss = False, 0
        t.scout_step += 1
        if t.scout_step >= 2 and ctx.judge is not None:
            ctx.judge.precompute(s, single=ctx.opts.boss3)
    tap_key(ctx, seen, "monster.close", "关闭（魔物详情）")


# ---------------------------------------------------------------- 路线
def need_for(ctx: Ctx) -> Need:
    """勾了的重开选项给现在这个区域的路线加的硬条件。接手的一局前面走过什么没看到，不加条件。"""
    o, s = ctx.opts, ctx.state
    if s.took_over:
        return Need()
    if s.area == 1 and o.marks1:
        return Need(marks=max(0, MARKS_WANTED - s.area_moves.count("mark")))
    if s.area == 2 and o.shop2:
        return Need(no_shop=True)
    if s.area == 4 and o.ex4:
        return Need(extremes=max(0, EXTREMES_WANTED - s.area_moves.count("extreme")))
    return Need()


def _plan(ctx: Ctx, col: int, starts: list[int], need: Need | None = None) -> Route:
    s = ctx.state
    values = tile_values(ctx.cfg["maze"].get("route_values"), s.hud.coins, s.area)
    constraint = need_for(ctx) if need is None else need
    route = best_route(s.area_map, col, starts, EDGE_THR, values, constraint)
    if (s.area not in (2,3) or not route.ok or route.unsure or None in route.kinds
            or getattr(ctx.opts, "score_mode", "") != "record" or ctx.opts.peak_score <= ctx.opts.settle
            or ctx.cfg["maze"].get("route_values") or not scoreplan.enabled(s, ctx.opts, ctx.cfg["maze"])):
        return route
    # 只在地图战斗、商店都能保留时，用一个事件格替换一个印记格。沿用全部重开条件。
    alt = best_route(s.area_map, col, starts, EDGE_THR, dict(values, event=values["mark"]+1), constraint)
    return alt if scoreplan.event_swap(route, alt) else route


def _accept(ctx: Ctx, route: Route, col: int, starts: list[int]) -> bool:
    """路线能不能走。不能走：安排撤退（勾的重开选项不满足 → 重开；地图没看准、走不到尽头 → 不重开，停下）。

    重开是拿时间换分数，所以先算账：不设条件的最优路线能拿多少（free），带条件的最优能拿多少（route）。
    差额没到 maze.reroll_min_gain 就不为这条条件重开（或者不为它牺牲路线），照 free 走 —— s.route 换成 free，
    后面的选格、日志、plan 事件都用它。离线实测（_probe/p4_reroll.py）四条条件在 14 张真地图上一共只值 0~100 分，
    而重开一次要白跑 60~170 秒。
    """
    s = ctx.state
    s.route = route
    floor = float(ctx.cfg["maze"].get("reroll_min_gain") or 0.0)
    need = need_for(ctx)
    # 勾的硬条件在这张图上根本满足不了（route.ok=False 而不是「满足但要少拿分」）：照旧是凑合走一条不满足条件的路，
    # 实测这种局大多到不了分数线（_probe/v2.py：有 skip 的 5 局均值 49,760、0/5 过线；没 skip 的 7 局均值 51,143、5/7 过线）。
    # maze.hard_restart_areas 里的区域改成「无解就撤退重开」；只在前几层这么做——那里重开只白跑一两分钟。
    if (not route.ok and not route.unsure and not route.dead_end and (need.marks or need.extremes or need.no_shop)):
        areas = {int(x) for x in str(ctx.cfg["maze"].get("hard_restart_areas") or "").replace("，", ",").split(",") if x.strip().isdigit()}
        cap = int(ctx.cfg["maze"].get("hard_restart_max") or 0)
        if cap > 0 and s.area in areas:
            used = int(ctx.services.get("hard_restarts", 0) or 0)
            option = _reroll_label(ctx)
            why = f"区域 {s.area}：{route.why}"
            if used < cap:
                ctx.services["hard_restarts"] = used + 1
                ctx.log.say(f"      {why}（勾了「{option}」）：这张图满足不了，撤退重开这一局（第 {used + 1}/{cap} 次）。")
                ctx.log.event("reroll_hard", area=s.area, col=s.col, why=route.why, option=option,
                              n=used + 1, cap=cap, value=round(route.value, 1), routes=route.routes)
                ctx.log.event("restart", **events.restart(层=s.area, 列=s.col, 原因=route.why, 选项=option,
                                                        第几次重开=used + 1))
                s.want_retreat(why, restart=True)
                return False
            ctx.log.say(f"      {why}：这张图满足不了，但硬重开已经用满 {cap} 次，这一次照不设条件的最优路线走。")
            ctx.log.event("reroll_hard_capped", area=s.area, col=s.col, why=route.why, n=used, cap=cap)
            free = _plan(ctx, col, starts, Need())
            if free.ok:
                s.route = free
                return True
    if floor > 0 and starts and not route.unsure and not route.dead_end and (need.marks or need.extremes or need.no_shop):
        free = _plan(ctx, col, starts, Need())
        if free.ok:
            gain = free.value - route.value
            if gain < floor and tuple(free.path) != tuple(route.path if route.ok else ()):
                s.route = free
                why_free = "条件不满足" if not route.ok else "按条件要少拿分"
                ctx.log.say(f"      区域 {s.area}：{route.why or why_free}。只为它多拿 {gain:.0f} 分，没到 {floor:.0f} 分，"
                            f"不为这个重开；照不设条件的最优路线走。")
                ctx.log.event("reroll_skip", area=s.area, col=s.col, why=route.why, gain=round(gain, 1), floor=floor,
                              value=round(free.value, 1))
                return True
    if route.ok:
        if route.unsure:
            ctx.log.say("      这张图上有没认出来的格子，分不清勾的重开选项满不满足：不为这个重开。")
        return True
    why = f"区域 {s.area}：{route.why}"
    option = _reroll_label(ctx)
    ctx.log.say(f"      {why}" + (f"（勾了「{option}」）" if option else "") + "：撤退" + ("重开。" if not route.dead_end else "。"))
    ctx.log.event("restart", **events.restart(层=s.area, 列=s.col, 原因=route.why, 选项=option, 第几次重开=ctx.services.get("restarts", 0)))
    s.want_retreat(why, restart=not route.dead_end)
    return False


def _reroll_label(ctx: Ctx) -> str:
    key = {1: "marks1", 2: "shop2", 4: "ex4"}.get(ctx.state.area)
    if key is None or not getattr(ctx.opts, key):
        return ""
    return next(sp["label"] for sp in type(ctx.opts).specs() if sp["key"] == key)


def _survey(ctx: Ctx, seen: Seen, rc: list) -> None:
    """看完地图就排路线。已确定重开的局不必再反向拖回起点。"""
    s, r = ctx.state, ctx.r
    sv = Survey(r, s.area, EDGE_THR, mid=s.mid_area, known_rules=_known_rules(ctx))

    def decide(m: AreaMap, starts: list[int]) -> bool:
        s.area_map = m
        r.log.say(f"      区域 {s.area} 一共 {m.last} 列：")
        for line in m.describe(EDGE_THR):
            r.log.say("        " + line)
        route = _plan(ctx, 1, starts)
        if _accept(ctx, route, 1, starts):
            route = s.route
            r.log.say(f"      路线：{route.text()}（{route.routes} 条走得通的路里得分期望最高的，约 {route.value:.0f} 分）")
            r.log.event("plan", area=s.area, path=[[c, ly] for c, ly in route.path], value=route.value, routes=route.routes, kinds=route.kinds)
            _gate_layout(ctx, route)
        return (s.retreat and s.restart and not s.mid_area and not s.took_over and not r.step_mode
                and not route.unsure and not route.dead_end and None not in route.kinds
                and sorted(x.ly for x in rc) == starts)

    m = sv.run(seen, decide=decide)
    if m is None:
        s.area_map, s.route = None, None
        return
    s.area_map, s.mid_area = m, False
    if sv.skipped_home:
        ctx.services["survey_refund"] = (s.area, len(s.moves))
    # 已在地图上连续核对了停稳与发光列（或完整的重开图）。下一眼仍须重新认出地图。
    if not r.step_mode and not s.took_over:
        r.settled = "map"


def _gate_layout(ctx: Ctx, route: Route) -> None:
    """第四区按用户配置的路线估值门槛重开。估值受双极难可达性影响，不能证明最终得分上限。"""
    s, cfg = ctx.state, ctx.cfg["maze"]
    gate = float(cfg.get("gate_area4") or 0)
    if (gate <= 0 or s.area != 4 or s.retreat or s.history_unseen
            or ctx.opts.abort_early != "on" or ctx.opts.settle < 51000
            or (scoreplan.enabled(s, ctx.opts, cfg) and not ctx.opts.spend)):
        return
    if (route.value >= gate or None in route.kinds or getattr(route, "unsure", False)
            or getattr(route, "dead_end", False)):
        return
    why = f"区域 4 最优路线估值 {route.value:.0f} 分（门槛 {gate:.0f}），按路线条件撤退重开"
    ctx.log.say("      " + why)
    ctx.log.event("gate_area4", area=4, value=round(route.value, 1), gate=gate, kinds=route.kinds, decision="redo")
    s.want_retreat(why, restart=True)
    s.aborted = True                             # 算「早撤」预算（abort_max），不占普通重开次数


def _implicit_step(ctx: Ctx) -> None:
    """上一下点的那一格没弹「移动目标确认」就直接进了内容，现在处理完回到地图了：那一格算走过了。
    接手进行中的一局时会这样——人物本来就站在那一格上、内容还没处理完（2026-12-02 真机：不记这一步，下一列就对不上，当成走不通撤退了）。
    玩家在「移动目标确认」上自己点了确认、把那一格走完了，也是这样（2026-12-09 排查包 215228）。
    看到斗技场或确认框写了事件时记事件格。其他格子按新战斗、确认框、全图的顺序核对。state.fight 还是点之前那一场的话不算：
    那是上一格的（215228：事件格被记成了上一格的普通战，估分多算了一场普通战，实际 50,000 估成 50,200）。"""
    s, t, m = ctx.state, ctx.state.tmp, ctx.state.area_map
    ly, t.pending_ly = t.pending_ly, None
    arena, t.pending_event = t.pending_event, False
    before, seen_kind = t.pending_fight, t.pending_move
    t.pending_fight, t.pending_move = None, None
    known = sorted(m.rows.get(s.col + 1, {}))
    row = min(known, key=lambda y: abs(y - ly), default=ly)
    fought = s.fight if s.fight is not None and s.fight is not before else None
    on_map = m.kind(s.col + 1, row)
    if arena or seen_kind == "event":
        kind, src = "event", "arena" if arena else "move"
    elif fought is not None and fought.kind:
        kind, src = fought.kind, "fight"
    elif seen_kind:
        kind, src = seen_kind, "move"
    else:
        kind, src = on_map or "unknown", "map"
    s.step_on(kind, row)
    what = KIND_NAMES.get(kind, "没认出来的格子")
    if seen_kind is not None:
        ctx.log.say(f"      刚才点的那一格弹了「移动目标确认」、确认不是我点的（我停手的时候走过去了）：这一格（{what}）算走过了。")
    else:
        ctx.log.say(f"      刚才点的那一格没弹「移动目标确认」就进去了（人物本来就站在这一格上）：这一格（{what}）算走过了。")
    ctx.log.event("implicit_step", col=s.col, ly=row, tile=kind, by=src)


def _choose_tile(ctx: Ctx, rc: list):
    """按路线选下一格。返回 None = 路线不能走，已经安排撤退。"""
    s, m = ctx.state, ctx.state.area_map
    known = sorted(m.rows.get(s.col + 1, {}))

    def row_of(tile) -> int:
        near = min(known, key=lambda y: abs(y - tile.ly), default=tile.ly)
        return near if abs(near - tile.ly) <= ROW_SNAP else tile.ly

    by_row = {row_of(x): x for x in rc}
    glow = sorted(by_row)
    if s.col >= 1 and s.cur_ly is not None:
        guess = m.nexts(s.col, s.cur_ly, EDGE_THR)
        if guess != glow:
            ctx.log.say(f"      注意：看全图时判断从这格能去 {'/'.join(row_name(y) for y in guess) or '（无）'}，"
                        f"实际发光的是 {'/'.join(row_name(y) for y in glow)}，以实际为准。")
            ctx.log.event("edge_mismatch", area=s.area, col=s.col, ly=s.cur_ly, guess=guess, glow=glow)
    for ly, x in by_row.items():                 # 走到跟前看得更清楚：补上这一列的格子类型
        m.set_tile(s.col + 1, ly, x.kind, True)
    route = _plan(ctx, s.col + 1, glow)
    if not _accept(ctx, route, s.col + 1, glow):
        return None
    route = s.route
    want = route.row_for(s.col + 1)
    return by_row[want] if want in by_row else min(rc, key=lambda x: abs(x.ly - want))


# ---------------------------------------------------------------- 最终首领跟前、撤退
def _final_score(ctx: Ctx) -> int | None:
    """走到最终首领跟前时估一下分：把它打掉的话最终分数是多少（公式见 score.py，和 V1.14 一样）。"""
    s = ctx.state
    if s.final_score is not None:
        return s.final_score
    if s.history_unseen:                         # 中途接手的：接手以前打了几场普通战、几场极难看不到，估出来只会偏低，干脆不估（2026-12-04 你定的）
        if not s.tmp.score_said:
            s.tmp.score_said = True
            ctx.log.say("      这一局是中途接手的：接手以前打了几场普通战、几场极难我没看到，不估分。")
            ctx.log.event("final_score", score=None, why="history_unseen", chars=s.hud.chars, relics=s.hud.relics,
                          normal_seen=s.moves.count("normal"), extreme_seen=s.moves.count("extreme"))
        return None
    c, rl = s.hud.chars, s.hud.relics
    n, e = s.moves.count("normal"), s.moves.count("extreme")
    if c is None or rl is None:
        if not s.tmp.score_said:
            s.tmp.score_said = True
            ctx.log.say("      左下角的角色数 / 遗物数没读出来，这一趟算不了分数。")
        return None
    s.final_score = score_if_cleared(c, rl, n, e)
    ctx.log.say(f"      现在：角色 {c}、遗物 {rl}，普通战 {n} 场、极难 {e} 场" + (f"，金币还剩 {s.hud.coins}" if s.hud.coins is not None else "")
                + f"。把最终首领打掉的话，最终分数是 {s.final_score:,}。")
    ctx.log.event("final_score", score=s.final_score, chars=c, relics=rl, normal=n, extreme=e, coins=s.hud.coins)
    console.progress(score=f"{s.final_score:,}")
    return s.final_score


def _confirm_final_hud(ctx: Ctx) -> bool:
    """末店离开后，至少两次连续看到与名单、遗物相符的计分数字。金币不参与结算。"""
    s = ctx.state
    counts = (s.hud.chars, s.hud.relics)
    if counts != (len(s.roster) + s.unknown_joins, len(s.relics)):
        return False
    observed = ctx.services.get("score_observed")
    matched = observed is not None and observed[:2] == counts
    for _ in range(3):
        check = ctx.r.look()
        if check.page != "map" or check.res.busy:
            return False
        fresh = ctx.eyes.hud(check.img)
        same = (fresh.get("chars"), fresh.get("relics")) == counts
        if same and matched:
            return True
        matched = same
    return False


def _final_gate(ctx: Ctx, seen: Seen) -> LapResult | None:
    """走到最终首领跟前。没勾「打掉最终首领并结算」：停在这里交给玩家。勾了：估分没到分数线 → 撤退重打（不用通行证、不算一局）；到了 → 打。"""
    s, o = ctx.state, ctx.opts
    s.at_final = True
    ctx.log.shot(seen.img, "before_final_boss", png=True)
    if (seen.page == "map" and o.spend and o.settle and o.score_mode == "steady"
            and not s.history_unseen and not s.took_over and not _confirm_final_hud(ctx)):
        s.settled = "hold"
        why = "最终首领前的角色数、遗物数未能连续核准，停止自动结算，保留当前进度。"
        ctx.log.say(why)
        ctx.log.event("settle", decision="hold", score=None, want=o.settle, why="unconfirmed_hud")
        return LapResult(ok=True, at_final=True, hold=True, why=why, score=None)
    score = _final_score(ctx)
    if not o.spend and ctx.services.get("soak"):     # 只在开发时的连跑测试：走到这里就算成了，撤退（不用门票）再跑下一局
        s.settled = "soak"
        ctx.log.say("      连跑测试：走到最终首领跟前了" + (f"（把它打掉能得 {score:,} 分）" if score is not None else "") + "，这一局到此为止，撤退。")
        ctx.log.event("settle", decision="soak", score=score, want=o.settle)
        s.want_retreat("连跑测试：走到最终首领跟前，撤退（不用门票）", restart=False)
        return None
    if not o.spend:
        s.settled = "hold"
        ctx.log.event("settle", decision="hold", score=score, want=o.settle)
        why = ("走到最终首领跟前了" + (f"（把它打掉能得 {score:,} 分）" if score is not None else "（中途接手的一局，不估分）" if s.history_unseen else "")
               + "。这一次没有勾「打掉最终首领并结算」，所以停在这里：你自己打掉它就结算；不想要这一局就在地图上点「撤退（无报酬）」"
                 "（撤退不扣通行证；结算时有票才用掉 1 张、拿到奖励，没票照样能打、只是没有奖励）")
        return LapResult(ok=True, at_final=True, hold=True, why=why, score=score)
    if o.settle > 0 and score is None:
        s.settled = "hold"
        reason = "history_unseen" if s.history_unseen else "missing_score"
        why = f"无法确认是否达到 {o.settle:,} 分，已停在最终首领前，请手动决定。"
        ctx.log.say(why)
        ctx.log.event("settle", decision="hold", score=None, want=o.settle, why=reason)
        return LapResult(ok=True, at_final=True, hold=True, why=why, score=None)
    if o.settle > 0 and score < o.settle:
        s.settled = "redo"
        why = f"估分 {score:,} 不到你定的 {o.settle:,}，不结算，撤退重打"
        ctx.log.say(f"      {why}。")
        ctx.log.event("settle", decision="redo", score=score, want=o.settle)
        s.want_retreat(why, restart=True)
        return None
    s.settled = "fight"
    ctx.log.say((f"      估分 {score:,}" + (f" 达到你定的 {o.settle:,}" if o.settle > 0 else "") if score is not None
                 else "      中途接手的一局，不估分" if s.history_unseen else "      分数没算出来（你没定分数线）")
                + "：打最终首领。打完游戏会自动结算"
                + (f"（你手上有 {s.passes_before} 张通行证，会用掉 1 张、拿到奖励）。" if (s.passes_before or 0) > 0
                   else "（通行证 0 张：照样能打完，只是结算拿不到奖励）。"))
    ctx.log.event("settle", decision="fight", score=score, want=o.settle)
    return None


def _retreat(ctx: Ctx, seen: Seen, ready: bool) -> None:
    """决定撤退了：等这一格的内容处理完（有发光的格子），点地图上的「撤退（无报酬）」。"""
    t = ctx.state.tmp
    if ready or t.map_idle >= 2:
        tap_key(ctx, seen, "map.retreat", f"撤退（无报酬）——{ctx.state.why}")
        t.map_idle = 0
    else:
        t.map_idle += 1
        ctx.r.wait_leave(seen.page, 3.0)
        ctx.keep_going()


def on_end(ctx: Ctx, seen: Seen) -> None:
    """「结束确认」。首领战失败后三个按钮的那种只点「撤退（无报酬）」；普通的那种要看到「将返还迷宫通行证」才点确认。"""
    s = ctx.state
    marks = ctx.eyes.end_dialog(seen.img)
    if marks["three"]:
        if ctx.r.tap(seen, BOX["end3.retreat"], "撤退（无报酬）——不带报酬、退回通行证") != "changed":
            s.ended = True
    elif marks["refund"]:
        if ctx.r.tap(seen, BOX["end.ok"], "确认（撤退，退回通行证）") != "changed":
            s.ended = True
    elif marks["nopay"]:
        # 零票时同一句写成「将结束挑战且无法获得报酬。」——手里没有票，退不退都一样，确认就是
        if ctx.r.tap(seen, BOX["end.ok"], "确认（撤退：手里没有通行证可退，确认框写的是「无法获得报酬」）") != "changed":
            s.ended = True
    else:
        halt(ctx, seen, "end_without_refund", "「结束确认」里既没看到「将返还迷宫通行证」也没看到「无法获得报酬」，不点确认，停下")
    ctx.r.wait_leave(seen.page)


# ---------------------------------------------------------------- 移动确认
def on_move(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, t = ctx.state, ctx.state.tmp
    kind = ctx.eyes.move_kind(seen.img)
    if kind is None:
        halt(ctx, seen, "move_type_unreadable", "「移动目标确认」里写的格子类型没认出来，停下")
    ctx.log.say(f"      这一格是：{MOVE_NAMES[kind]}")
    ctx.log.event("move_type", tile=kind)
    t.pending_move = kind                        # 确认要是没点成（你在动模拟器、自己点了确认），回到地图补记这一步时用
    if kind == "boss" and s.area == 5 and s.settled != "fight":      # 地图上没认出下一格是首领、到了确认框才知道
        held = _final_gate(ctx, seen) if not s.settled else None
        if s.settled != "fight":
            tap_key(ctx, seen, "move.cancel", "取消（这一次不打最终首领）")
            return held
    if kind == "mark":                           # 地图上没认准、到了确认框才知道是印记格：这时也来得及先算（局面没变就不重复算）
        team.pre_marks(ctx)
    if ctx.r.tap(seen, BOX["move.ok"], f"确认（移动到{MOVE_NAMES[kind]}）") == "changed":
        return None
    s.step_on(kind, t.pending_ly)
    prev = s.fight
    s.fight = Fight(kind=kind) if kind in BATTLE_KINDS else None
    if s.fight is not None and prev is not None and prev.result is False and prev.kind == kind:
        s.fight.lost, s.fight.attempt = prev.lost, prev.attempt      # 上一次输了但败北被免除、又走回这一格：输过的队接着排除
    if s.area_map is not None and s.cur_ly is not None and kind in BATTLE_KINDS:
        s.area_map.set_tile(s.col, s.cur_ly, kind, True)
    t.arriving, t.arrive_wait, t.pending_ly = True, 0, None
    t.pending_fight, t.pending_move = None, None
    ctx.r.wait_leave(seen.page)
    return None


PAGES = {
    "map": Page(on_map, same_limit=12),
    "dlg_move": Page(on_move, stage=INSIDE),
    "dlg_monster": Page(on_monster, stage=INSIDE),
    "dlg_end": Page(on_end, stage=INSIDE),
}
