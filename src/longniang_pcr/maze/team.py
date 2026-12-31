"""子流程：编队换人。「队伍编组」对话框里读名单、问判断模块、点卡，一件事一个函数。

派谁上场只有一条路：问判断模块。名单上认不出的卡不上场；判断模块给几个人就上几个人。
首领战有三个队伍页签：判断模块一次给出编几队、怎么分、谁先上，多出来的页签留空。
认卡片靠卡片左上角的「等级」两个字，所以排序不是「等级」时先换回来。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from longniang_pcr import paths
from longniang_pcr.ops.layout import BOX, IME_OK, LIST_DRAG, LIST_STEP, LIST_TOP, ROW_STEP
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.ui import console
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import BEAT, halt, names, tap_key, tap_wait
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.loop import Ctx, Page
from longniang_pcr.maze import exset as EXS
from longniang_pcr.ops import ocr
from longniang_pcr.ops.vision.pages import to_norm

ATTR_TABS = ["fire", "water", "wind", "light", "dark"]
TAB_CN = {"all": "全部", "fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗"}
COLS = 8                    # 名单一行几张卡
MAX_LIST_SCROLL = 10        # 一个页签最多往下翻几次
MAX_SCROLLS = 80            # 一次编队里名单一共最多翻这么多次
MAX_TAB_TAPS = 30
MAX_CLEARS = 8
MAX_SEEK = 14               # 为了找一张卡最多翻这么多次
CHECK_WAITS = 3             # 点了卡以后对勾要半秒左右才变：认得出那张卡、对勾却没变，最多等这么多眼，再补点一次，还不变才停
GLOW_LOOKS = 8              # 点完卡那张卡上闪一圈光、认不出来：名单没动过就原地等，最多等这么多眼（慢电脑上闪得久）
SORT_TAPS = 3
IME_TAPS = 2
EMPTY_WAITS = 3
SHORT_FIX = 2               # 成员栏人数不够时最多补编几次；补完还不够就停（绝不带着半队人去开打）——评审 astra P0
WIPE_WAITS = 6              # 翻队伍页签：点了以后最多等这么多眼
KEEP_LOOKS = 2              # 「普通战斗不换队」：成员栏数出来不到 5 个人时再看这么多眼（对话框刚弹出来，成员栏可能还没画全）
START_GUARD = 120.0         # 点过「战斗开始」以后这么久之内，画面即使还被认成「队伍编组」也只等不点（首领战读盘+入场动画十几秒）
START_RETRY = 15.0          # 等这么久画面还没走，就在同一个页签上再点一次「战斗开始」（绝不换页签）
START_TRIES = 2             # 最多补点这么多次，还不走就不再点、等它（真卡住由外层超时兜底）
DROP_SETTLE = 0.9           # 成员栏点了一下「先下场」：这么久之内同一个位置还画着人，只等不补点（卡片退场动画 0.1~0.2 秒，抓屏 0.17 秒，实测会看到 5 次重复点同一个坑）
DROP_WAITS = 4              # 等这么多眼还不动才补点一次
DROP_PAUSE = 0.3            # 等的这一眼停多久


@dataclass
class Edit:
    """一次编队做到哪了（一个队伍页签一份）。"""
    boss_tab: int
    phase: str = "clear"                         # clear 清空成员栏 → scan 看名单 → apply 点卡 → done
    tabs: list[str] | None = None                # 要看哪几个页签
    ti: int = 0
    pool: list[tuple[str, int, int, int | None]] = field(default_factory=list)   # (页签, 在页签里排第几张, cid, 角色编号)
    selected: set[int] = field(default_factory=set)      # 看名单时已经盖着对勾的卡
    lent: set[int] = field(default_factory=set)          # 借来的角色的卡（右上角蓝色小人 + 转圈箭头）
    busy: set[int] = field(default_factory=set)          # 已经编进别的队伍的卡
    queue: list[tuple[str, int]] = field(default_factory=list)   # 还要点的：("add" / "drop", cid)
    pending: tuple[str, int] | None = None       # 刚点了一下，等对勾变
    tries: int = 0                               # 点完（补点完）以后看了几眼
    same: int = 0                                # 其中认得出那张卡、对勾没变的眼数
    retapped: bool = False                       # 这一下已经补点过了
    tap_at: tuple[int, int] = (0, 0)             # 点的时候名单翻过几次、页签点过几次：之后变了 = 名单动过
    tab_taps: int = 0
    clears: int = 0
    scroll: int = 0                              # 现在这个页签往下翻了几次
    scrolls: int = 0
    seek: int = 0
    seek_at: tuple | None = None
    changed: bool = False                        # 这一队换过人
    equipped: bool = False                       # 换人以后自动装备过了
    full_tabs: set[str] = field(default_factory=set)
    empty_waits: int = 0
    added: int = 0
    keep: str = ""                               # 「普通战斗不换队」：""没看过 / no 照常换队 / scan 看完名单认出是谁再定 / kept 不换
    keep_looks: int = 0
    fast: bool = False                           # 快速编队：不整份重扫名单，直接按角色表里的属性切页签找卡
    fast_tried: bool = False                     # 这一队已经试过快速编队了（退回来以后不再试，免得来回打转）
    fill: list[int] = field(default_factory=list)  # 快速编队还要上场的角色编号
    fill_i: int = 0                              # 上到第几个了
    fill_seek: int = 0                           # 这一个角色所在的页签翻了几次还没看见他
    fill_cleared: bool = False                   # 快速编队时成员栏已经请空过了（请一次就够，别把刚上场的又请下去）
    fast_same: bool = False                      # 这一队和上一场一模一样：一下都不用点，直接点「战斗开始」
    diff: bool = False                           # 差异编辑：成员栏认得出现在是谁，只点该下场的、再把差的那几个补上
    member_waits: int = 0
    diff_bad: bool = False                       # 差异编辑已经退回整栏清空过一次了，这一队不再试
    want: list[int] = field(default_factory=list)  # 这一场要的 5 个人（差异编辑时 fill 只是要新补上的那部分）
    drop_slot: int = -1                          # 刚点了成员栏第几个下场（-1 = 没点过）
    drop_at: float = 0.0                         # 那一下是什么时候点的
    drop_n: int = 0                              # 点的时候成员栏里有几个人
    drop_waits: int = 0                          # 点完还看到同一个位置有人：已经多等了几眼
    short_refill: int = 0                        # 成员栏人数不够时已经补编过几次（防呆：绝不带着半队人去开打）
    join_candidate: tuple[int, int] | None = None
    join_checked: bool = False


def _edit(ctx: Ctx, boss_tab: int) -> tuple[Edit, bool]:
    """这一队的编队进度；第二个值：是不是刚新开的（新开时名单上的卡重新编号，调用的人要把画面重新读一遍）。"""
    ed = ctx.services.get("edit")
    if ed is not None and ed.boss_tab == boss_tab:
        return ed, False
    ctx.eyes.team_reset()
    ed = ctx.services["edit"] = Edit(boss_tab, phase="clear" if boss_tab else "scan")
    return ed, True


def reset(ctx: Ctx) -> None:
    """离开「队伍编组」（开打了、回地图了）：下一次进来从头看。"""
    ctx.services.pop("edit", None)
    ctx.services.pop("equip_back", None)
    ctx.services.pop("sort", None)
    ctx.services.pop("ime", None)
    ctx.services.pop("wipe", None)
    ctx.services.pop("wiped", None)
    ctx.services.pop("unit_info", None)


# ---------------------------------------------------------------- 队伍编组
def on_team(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    if s.stage < INSIDE:                         # 一开始游戏就停在一局的「队伍编组」上：点「取消」回战斗准备，再从地图接手
        if not ctx.opts.resume:
            halt(ctx, seen, "running_lap", "游戏停在一局进行中的「队伍编组」上，这一次没点「接着打」，不动它，停下")
        tap_key(ctx, seen, "team.cancel", "取消（接着打进行中的一局：先退出编队，回地图接手）")
        return None
    if s.retreat:                                # 已经决定撤退：这一队不编了，取消退出编队 → 战斗准备 → 查看地图 → 地图上撤退
        tap_key(ctx, seen, "team.cancel", "取消（这一局要撤退了，不编队）")
        return None
    if s.fight is None:
        halt(ctx, seen, "team_without_battle", "到了「队伍编组」，但不知道这是哪一场战斗（前面的步骤没看到），停下")
    ts: TeamScreen = ctx.eyes.team(seen.img)
    if s.area >= 5 and (s.fight.kind == "boss" or ts.boss_tab) and s.settled != "fight":
        halt(ctx, seen, "final_not_confirmed", "尚未核实最终首领的结算条件，已停止编队。请从地图确认。")
    ctx.keep_going()                             # 在这一页上要点很多下，原地不动由下面各自的上限管
    st = ctx.services.get("starting")            # 刚点过「战斗开始」：读盘期间画面还被认成队伍编组，这一段时间只等不点
    if isinstance(st, dict):
        waited = time.time() - st["at"]
        if waited < START_GUARD:
            if waited >= START_RETRY and st["tries"] < START_TRIES:      # 画面一直不走：同一个页签上补点一次，绝不翻到队伍 2、3
                st["tries"] += 1
                st["at"] = time.time()
                ctx.r.tap(seen, BOX["team.start"], f"战斗开始（等了 {waited:.0f} 秒画面还没走，队伍 {st['tab']} 上再点一次：第 {st['tries']} 次）")
            ctx.r.pause(0.5)
            return
        ctx.services.pop("starting", None)
    if ts.ime:
        return _close_ime(ctx, seen)
    if ctx.services.get("wipe") is not None and ts.boss_tab:
        return _wipe(ctx, seen, ts, ctx.services["wipe"])
    eb = ctx.services.get("equip_back")
    if eb is not None and eb.get("dir") and ts.boss_tab and eb.get("fight") is s.fight:
        return _equip_back(ctx, seen, ts, eb)
    if (ts.boss_tab > 1 and ctx.services.get("first_team") is not s.fight
            and ctx.services.get("edit") is None and not ctx.services.get("wiped")):
        # 首领战一进来页面会记住上一次停在哪个队伍：先在现在这个队伍上编，队伍 1 就一直空着，最后在队伍 3 点「战斗开始」
        # 怎么点都没反应（2026-12-08 真机：队伍 1 空、5 个人落在队伍 2，卡在首领上重复点了 8 分钟）。一律先回队伍 1。
        ctx.r.tap(seen, BOX["team.cancel"], f"队伍{ts.boss_tab - 1}（先进队伍 1 编：页面上停在队伍 {ts.boss_tab}，在那儿编会让队伍 1 空着）")
        return
    ed, fresh = _edit(ctx, ts.boss_tab)
    if fresh:
        # 卡的编号刚清零：上面那一眼里的编号还是上一场的，照它记名单的话，后面按新编号找卡会点到别人头上
        # （2026-12-02 真机：第二场起「上场：纺希」点到了厄里斯）。清零以后重新读一遍再用。
        ts = ctx.eyes.team(seen.img)
    if _check_missing_join(ctx, ts, ed):
        return None
    if not ed.keep and not _keep_check(ctx, seen, ts, ed):
        return None
    n_teams = _teams_wanted(ctx)
    fill = ts.boss_tab == 0 or n_teams is None or ts.boss_tab <= n_teams
    if ed.phase == "clear" and not _clear_members(ctx, seen, ts, ed, fill):
        return None
    if ed.phase == "scan" and not _scan(ctx, seen, ts, ed):
        return None
    if ed.phase == "fill" and not _fill(ctx, seen, ts, ed):
        return None
    if ed.phase == "plan":
        _plan(ctx, seen, ts, ed)
        return None
    if ed.phase == "apply" and not _apply(ctx, seen, ts, ed):
        return None
    _finish(ctx, seen, ts, ed, fill)
    return None


def _teams_wanted(ctx: Ctx) -> int | None:
    """首领战这一次要编几队（问过判断模块以后才知道）。"""
    f = ctx.state.fight
    return len(f.teams) if f.teams else None


def _close_ime(ctx: Ctx, seen: Seen) -> None:
    n = ctx.services["ime"] = ctx.services.get("ime", 0) + 1
    ctx.log.shot(seen.img, "team_ime_open", png=True)
    if n > IME_TAPS:
        raise Halt("队伍编组里弹出了输入法，点「确定」也收不起来，停下")
    ctx.log.say("      名单顶上的搜索框被按到了、弹出了输入法。什么都没输入，点「确定」把它收起来。")
    ctx.r.tap(seen, IME_OK, "确定（收起输入法，搜索框是空的）")
    ctx.r.pause(BEAT + 0.5)


def on_sort(ctx: Ctx, seen: Seen) -> None:
    """「分类」对话框（排序）：工具不再改排序——找卡看卡片本身、认人看头像，按什么排都认得出（2026-12-05 用户定）。
    它开着（不是工具点开的）就点「取消」关掉，什么都不改；关了好几次还在，停下。"""
    st = ctx.services.setdefault("sort", {"closes": 0})
    st["closes"] = st.get("closes", 0) + 1
    if st["closes"] > SORT_TAPS:
        ctx.log.shot(seen.img, "sort_stuck", png=True)
        raise Halt("「分类」对话框点了几次「取消」都关不掉，停下")
    ctx.keep_going()
    tap_key(ctx, seen, "sort.cancel", "取消（「分类」对话框不是工具要开的：什么都不改，关掉）")


# ---------------------------------------------------------------- 清空成员栏、看名单
def _wipe(ctx: Ctx, seen: Seen, ts: TeamScreen, w: dict) -> None:
    """首领战：把 origin 后面的队伍一队一队清空（往后翻用右下角的「队伍 N」，清完用它左边那个「队伍 N-1」翻回来），
    回到 origin 那一队以后从头编。只在队伍页签 2、3 上点左边那个按钮——队伍 1 上同一个位置是「取消」。"""
    k = w["origin"]
    if not w["back"]:
        if ts.boss_tab <= k:                     # 刚点了「队伍 k+1」，画面还没翻过去
            w["waits"] += 1
            if w["waits"] > WIPE_WAITS:
                halt(ctx, seen, "team_wipe_stuck", "点了下一队的按钮，队伍页签一直没翻过去，停下")
            ctx.r.pause(0.5)
            return
        w["waits"] = 0
        there = [i for i, m in enumerate(ts.members) if m is not None]
        if there:
            w["clears"] += 1
            if w["clears"] > 3 * MAX_CLEARS:
                halt(ctx, seen, "team_clear_stuck", "成员栏里的人点了好几次都没下去，停下")
            ctx.r.tap(seen, ts.members[there[-1]], f"成员栏第 {there[-1] + 1} 个先下场（队伍 {ts.boss_tab} 先清空：前面的队伍要用这里的人）", card=True)
            ctx.r.pause(BEAT)
            return
        if ts.boss_tab < 3:
            ctx.r.tap(seen, BOX["team.start"], f"队伍{ts.boss_tab + 1}（接着清空后面的队伍）")
            ctx.r.pause(BEAT + 0.3)
            return
        w["back"] = True
    if ts.boss_tab > k:
        w["waits"] += 1
        if w["waits"] > 2 * WIPE_WAITS:
            halt(ctx, seen, "team_wipe_stuck", "后面的队伍清空了，但翻不回前面那一队，停下")
        if ts.boss_tab >= 2:                     # 左边那个按钮：队伍 2、3 上是「回上一队」，队伍 1 上是「取消」，所以只在 2、3 上点
            ctx.r.tap(seen, BOX["team.cancel"], f"队伍{ts.boss_tab - 1}（后面的队伍清空了，回去编队伍 {k}）")
        ctx.r.pause(BEAT + 0.3)
        return
    ctx.services.pop("wipe", None)
    ctx.services["wiped"] = True                 # 这一次编队只清一遍：再碰到点不上来的人就不上了，不来回翻
    ctx.services.pop("edit", None)               # 回来了：卡重新编号、名单重新看（暗着的卡现在亮了，样子变了）
    return


def _just_dropped(ed: Edit, slot: int, n: int) -> bool:
    """刚点过这个位置下场、人数还没少：先等一等，别对着同一个坑补点（2026-12-08 真机：同一个位置连点 5 下才空）。"""
    if ed.drop_slot != slot or n < ed.drop_n or time.time() - ed.drop_at >= DROP_SETTLE:
        return False
    ed.drop_waits += 1
    return ed.drop_waits <= DROP_WAITS


def _drop_tapped(ed: Edit, slot: int, n: int) -> None:
    ed.drop_slot, ed.drop_at, ed.drop_n, ed.drop_waits = slot, time.time(), n, 0


def _clear_members(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, fill: bool) -> bool:
    """把成员栏里的人都点下去。清完了返回 True。"""
    there = [i for i, m in enumerate(ts.members) if m is not None]
    if there:
        if _just_dropped(ed, there[-1], len(there)):
            ctx.r.pause(DROP_PAUSE)
            return False
        ed.clears += 1
        if ed.clears > MAX_CLEARS:
            halt(ctx, seen, "team_clear_stuck", "成员栏里的人点了好几次都没下去，停下")
        ctx.r.tap(seen, ts.members[there[-1]], f"成员栏第 {there[-1] + 1} 个先下场（{'这一队重新编' if fill else '这一队留空'}）", card=True)
        _drop_tapped(ed, there[-1], len(there))
        ed.changed = True
        ctx.r.pause(BEAT)
        return False
    ed.selected.clear()
    ed.phase = "scan" if fill and not ed.pool else ("plan" if fill else "done")
    return True


def _tap_tab(ctx: Ctx, seen: Seen, ed: Edit, name: str) -> None:
    ed.tab_taps += 1
    if ed.tab_taps > MAX_TAB_TAPS:
        halt(ctx, seen, "team_tab_stuck", "队伍编组上面的页签点了很多次都没切过去，停下")
    if ctx.r.tap(seen, ctx.eyes.tab_box(name, ed.boss_tab > 0), f"名单页签「{TAB_CN.get(name, name)}」") != "changed":
        ed.scroll = ed.seek = 0                  # 换了页签，名单回到最上面
    ctx.r.pause(BEAT)


def _scroll(ctx: Ctx, seen: Seen, ed: Edit, down: bool, dist: float | None = None) -> None:
    """把名单往下翻（或者往上翻回去）。拖完按住一下再抬手，名单不会被甩出去继续滑。"""
    ed.scrolls += 1
    if ed.scrolls > MAX_SCROLLS:
        halt(ctx, seen, "team_scroll_stuck", "队伍编组的名单翻了很多次还没弄完，停下")
    boss = ed.boss_tab > 0
    x, y = LIST_DRAG
    step = min(float(dist if dist is not None else LIST_STEP[boss]), y - LIST_TOP[boss])
    a, b = ((x, y), (x, y - step)) if down else ((x, y - step), (x, y))
    if ctx.r.swipe(seen, a, b, f"名单往{'下' if down else '上'}翻", duration=0.55, hold_end=0.25) != "changed":
        ed.scroll += 1 if down else -1
    ctx.r.pause(BEAT + 0.3)


def _attr_tab(ctx: Ctx, unit: int) -> str | None:
    """这个角色在名单的第几个属性页签：角色表里 talent 1~5 就是火水风光暗，和页签顺序一样。"""
    gd = getattr(ctx.judge, "gd", None)
    u = (getattr(gd, "units", None) or {}).get(unit) if gd is not None else None
    try:
        t = int(getattr(u, "talent", 0) or 0)
    except (TypeError, ValueError):
        return None
    return ATTR_TABS[t - 1] if 1 <= t <= len(ATTR_TABS) else None


def _check_missing_join(ctx: Ctx, ts: TeamScreen, ed: Edit) -> bool:
    """地图恰好多一人时，用两次独立读到的编队卡片核对。仅首次发现可信候选时再看一眼。"""
    s = ctx.state
    if (ed.join_checked or not ctx.services.get("missing_join") or not ctx.judge or s.took_over or s.unknown_joins != 1
            or s.hud.chars != len(s.roster) + 1 or s.fight.teams or ts.boss_tab > 1):
        return False
    ed.join_checked = True
    ids = [c.unit for c in ts.cards]
    extra = [c for c in ts.cards if c.unit not in s.roster]
    if ts.tab != "all" or len(ids) < 2 or None in ids or len(set(ids)) != len(ids) or len(extra) != 1:
        return False
    card = extra[0]
    if (card.selected or card.busy or card.borrowed is not False or not (.95 <= card.direct_score <= 1.001)
            or not ctx.judge.available(card.unit, False)):
        return False
    current = (card.cid, card.unit)
    if ed.join_candidate is None:
        ed.join_candidate, ed.join_checked = current, False
        ctx.r.pause(0.2)
        return True
    if ed.join_candidate == current:
        s.join(card.unit)
        s.unknown_joins = 0
        ctx.services.pop("missing_join", None)
        ctx.log.event("join_recovered", unit=card.unit, roster=len(s.roster), score=round(card.direct_score, 3))
        ctx.log.say(f"      编队页两次核对，补记了{names(ctx, [card.unit])}。现在名单与地图一致，共 {len(s.roster)} 人。")
    return False


def _fastable(ctx: Ctx) -> bool:
    """能不能不整份重扫名单：名单上是谁、一共几个人状态里已经有（和地图上的角色数对得上）才算数。
    名单是这一局里慢慢攒起来的（每加入一个人记一笔），地图上的角色数能对上就说明没有漏掉的人。"""
    s = ctx.state
    if not bool((ctx.cfg.get("maze") or {}).get("team_fast", True)):
        return False
    if ctx.opts.keep_team:                       # 「普通战斗不换队」要先看名单认出现在队里是谁
        return False
    if len(s.roster) < 5 or getattr(ctx.judge, "gd", None) is None:
        return False
    return (s.hud.chars is not None and s.hud.chars == len(s.roster) + s.unknown_joins
            and len(ctx.judge.usable_roster(s)) >= 5)


def _scan_fallback(ctx: Ctx, ed: Edit) -> bool:
    """快速编队走不通（判断模块给不出队、或者有角色不知道在哪个页签、或者名单上翻遍了没看见）：
    退回整份名单扫一遍，后面照原来的路子走。"""
    if ed.tabs is not None:
        return False
    ed.fast, ed.fill, ed.fill_i, ed.fill_seek = False, [], 0, 0
    ed.fill_cleared, ed.fast_same = False, False
    ed.tabs, ed.ti, ed.phase = None, 0, "scan"
    return False


def _members_here(ts: TeamScreen) -> list[int] | None:
    """成员栏现在这几个人是谁（占着的格子都认得出、没有重复）；有一个认不出就返回 None。
    不满 5 个照样返回（开局 3 人队、或者正编到一半），长短由调用方自己比（评审 astra / neon：长度要一起核）。"""
    units = list(ts.member_units or [])
    here: list[int] = []
    for i, m in enumerate(ts.members):
        if m is None:
            continue
        u = units[i] if i < len(units) else None
        if u is None:
            return None
        here.append(int(u))
    if len(set(here)) != len(here):
        return None
    return here


def _same_members(ts: TeamScreen, full: list[int], cached: list[int] | None) -> bool:
    """成员栏能看全时以画面为准。单队缓存只能补读不到的头像，不能覆盖明确的冲突。"""
    here = _members_here(ts)
    if here is not None:
        return len(here) == len(full) and set(here) == set(full)
    if ts.boss_tab or not cached or len(cached) != len(full) or set(cached) != set(full):
        return False
    occupied = [i for i, m in enumerate(ts.members) if m is not None]
    units = ts.member_units or []
    visible = [int(units[i]) for i in occupied if i < len(units) and units[i] is not None]
    return (len(occupied) == len(full) and len(set(visible)) == len(visible)
            and set(visible).issubset(full))


def _cur_team(f, ed: Edit) -> list[int]:
    """这一页该编的是哪一队（首领战三份名单按页签取；别处的名单只有一份）。
    评审 astra / neon 指出：写死 teams[0] 会在队伍 2、3 上拿队伍 1 的名单去补编。"""
    teams = list(getattr(f, "teams", ()) or ())
    if not teams:
        return []
    k = max(int(getattr(ed, "boss_tab", 0) or 0), 1) - 1
    if k >= len(teams):
        # 多队模式下页签超出名单：宁可返回空（下面会按「没人可上」等/停），也不静默拿队伍 1 的名单去补别的队（评审 astra）
        return []
    out: list[int] = []
    for u in teams[k]:
        if int(u) not in out:
            out.append(int(u))
        if len(out) >= 5:
            break
    return out


def _redo_whole(ctx: Ctx, ed: Edit, full: list[int], why: str, result: str) -> bool:
    """退回「整栏清空、照整队重编」：差异编辑的几条退出口子共用一份重置（评审 astra / neon：
    以前各口子各写一套，漏了 selected / clears / phase，重编时会跳卡、会提前触顶停机、还会死循环）。"""
    ed.diff, ed.diff_bad = False, True
    ed.want, ed.fill, ed.fill_i = [], list(full), 0
    ed.fill_cleared, ed.fast_same = False, True
    ed.fill_seek = 0
    ed.pending, ed.tries, ed.same, ed.retapped = None, 0, 0, False
    ed.drop_slot, ed.drop_at, ed.drop_n, ed.drop_waits = -1, 0.0, 0, 0
    ed.selected.clear()
    ed.clears = 0
    ed.empty_waits = ed.member_waits = 0
    ed.phase = "fill"
    if why:
        ctx.log.say(why)
    ctx.log.event("team_diff", result=result, team=list(full))
    return False


def _plan_diff(ctx: Ctx, ts: TeamScreen, ed: Edit, full: list[int]) -> None:
    """成员栏里已经有这一场要用的几个人：只把多余的请下去、把差的那几个补上来。
    整栏清空那套是 5 下下场 + 5 下上场，一个人都不用换的时候白白 10 下（实测相邻两场平均能留 1.6~2.4 人）。"""
    here = _members_here(ts)
    if here is None:
        return
    keep = [u for u in full if u in set(here)]
    add = [u for u in full if u not in set(here)]
    if not keep:
        return                                   # 一个都留不下：整栏清空更省
    if not add:                                  # 只是多出来了人（成员栏是这一队的超集）：只点下场
        add = []
    ed.diff, ed.want = True, list(full)
    ed.fill, ed.fill_i = add, 0
    if add:
        ctx.log.say(f"      成员栏认出来了：{names(ctx, keep)} 留着不动，只把 {names(ctx, add)} 换上来（少点 {2 * len(keep)} 下）。")
    else:
        ctx.log.say(f"      成员栏认出来了：{names(ctx, keep)} 就是这一队，只把多出来的请下场（少点 {2 * len(keep)} 下）。")
    ctx.log.event("team_diff", result="plan", keep=list(keep), add=list(add), team=list(full))


def _wait_for_members(ctx: Ctx, seen: Seen, ed: Edit) -> bool:
    """点击后特效会遮住留队头像。等下一帧再核对，不能在同一张模糊截图上改做全清。"""
    ed.member_waits += 1
    if ed.member_waits <= 3:
        ctx.r.pause(DROP_PAUSE)
        return True
    if ed.member_waits == 4:
        verify = getattr(ctx.r, "verify_window", None)
        if verify and verify(seen.img):
            ctx.log.event("team_diff", result="recheck_capture")
            return True
    return False


def _drop_extra(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, full: list[int]) -> bool:
    """差异编辑：成员栏里认得出的、这一场用不到的人，点他下场（一眼一下）。返回 True = 这一眼点过了。"""
    if ed.diff and ed.drop_at and _members_here(ts) is None:
        if _wait_for_members(ctx, seen, ed):
            return True
        _redo_whole(ctx, ed, full, "      换人后仍有头像不清楚，下一帧重新编队。", "unknown")
        return True
    ed.member_waits = 0
    units = list(ts.member_units or [])
    want = set(full)
    for i, m in enumerate(ts.members):
        if m is None:
            continue
        u = int(units[i]) if i < len(units) and units[i] is not None else None
        if u is None:                            # 有人认不出来：不知道是谁就不点，整栏清空重编（多花几下，绝不点错）
            if ed.diff:
                # 退回去整栏重编时要把「要上的」恢复成整队：ed.fill 这时只是差的那几个，
                # 2026-12-08 真机就是这样只上了 1 个人就开打（「战斗开始（1 人）」）。
                return _redo_whole(ctx, ed, full, "      成员栏有一个人认不出来：不省了，整栏清空重新编。", "unknown")
            return False
        if u in want:
            continue
        if _just_dropped(ed, i, sum(1 for x in ts.members if x is not None)):
            ctx.r.pause(DROP_PAUSE)
            return True
        ed.clears += 1
        if ed.clears > MAX_CLEARS:
            halt(ctx, seen, "team_clear_stuck", "成员栏里的人点了好几次都没下去，停下")
        ctx.r.tap(seen, m, f"成员栏第 {i + 1} 个先下场（这一场用不到「{names(ctx, [u])}」，留着的不动）", card=True)
        _drop_tapped(ed, i, sum(1 for x in ts.members if x is not None))
        ed.changed = True
        ctx.r.pause(BEAT)
        return True
    return False


def _diff_ok(ts: TeamScreen, full: list[int]) -> bool:
    """差异编辑做完了：成员栏认出来的人正好是这一场要的 5 个。"""
    here = _members_here(ts)
    return here is not None and len(here) == len(full) and set(here) == set(full)


def _diff_give_up(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, full: list[int]) -> bool:
    """差异编辑做完对不上（认错了人 / 有一下没点下去）：退回整栏清空重编一次。返回 False 继续。"""
    return _redo_whole(ctx, ed, full, "      差异编辑对不上（成员栏和这一场要的人不齐）：整栏清空重新编一遍。", "redo")


def _fill(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """快速编队：不整份重扫名单，直接按角色表里的属性切到他的页签、在屏幕上找到这张卡点下去。
    实测一局 15 场战斗，队伍编组里 223 下点击有一半是「切属性页签」这种重复动作，而角色在哪个页签是数据里写死的。"""
    s, f = ctx.state, ctx.state.fight
    if ed.pending is not None:
        if not _check_pending(ctx, seen, ts, ed):
            return False
        ed.fill_i += 1
        ed.fill_seek = 0
        return False
    if not f.teams:
        if not decide(ctx, set()) or not f.teams:
            return _scan_fallback(ctx, ed)
        ed.fill = _cur_team(f, ed)
        ed.fill_i = ed.fill_seek = 0
        ed.changed = True
        ctx.log.say("      名单不重扫了：角色在哪个属性页签是游戏数据里写死的，直接切过去点（省下每场重扫五个页签）。")
        ctx.log.event("team_fast", team=list(ed.fill), roster=len(s.roster))
    order = {t: i for i, t in enumerate(ATTR_TABS)}
    full = list(ed.want or ed.fill)               # 这一场要的 5 个人（差异编辑时 ed.fill 只是要新补上的那几个）
    want = sorted(ed.fill, key=lambda u: order.get(_attr_tab(ctx, u) or "", 99))
    if not full:                                 # 空目标才退回重扫；3 人队（开局只有 3 个）是合法的（评审 astra）
        return _scan_fallback(ctx, ed)
    if not ed.fill_cleared and not ed.fast_same:
        ed.fast_same = True
        known = _team_now(ctx)
        if _same_members(ts, full, known):
            # 这一场要的人和成员栏里的正好一样（工具自己记得编过这几个人、你也没动过模拟器）：
            # 清空再重上白白多 10 下，直接点「战斗开始」。
            ctx.log.say("      这一队和上一场一模一样：不点卡，直接开打。")
            ctx.log.event("team_fast_same", team=full)
            ed.fill_cleared, ed.fill_i, ed.changed = True, len(want), False
        elif not ed.diff_bad:                     # 成员栏认得出现在是谁：只点该下场的、再补差的那几个
            _plan_diff(ctx, ts, ed, full)
    if not ed.fill_cleared:
        if ed.diff:
            if _drop_extra(ctx, seen, ts, ed, full):
                return False
            if ed.diff:                           # 该下的都下去了：留着的人不动，直接补差的那几个
                ed.selected.clear()
                ed.fill_cleared = True
                ed.phase = "fill"
                return False
        if _clear_members(ctx, seen, ts, ed, True):   # 认不出来 / 一个能留的都没有：整栏清空重编
            ed.fill_cleared = True
        ed.phase = "fill"
        return False
    if ed.fill_i >= len(want):
        if ed.diff and not _diff_ok(ts, full):
            if _members_here(ts) is None and _wait_for_members(ctx, seen, ed):
                return False
            return _diff_give_up(ctx, seen, ts, ed, full)
        ed.phase = "done"
        return True
    u = want[ed.fill_i]
    tab = _attr_tab(ctx, u)
    if tab is None:
        return _scan_fallback(ctx, ed)
    if ts.tab != tab:
        _tap_tab(ctx, seen, ed, tab)
        return False
    cards = [c for c in ts.cards if c.unit == u]
    card = next((c for c in cards if not c.borrowed), cards[0] if cards else None)
    if card is not None and not ctx.judge.available(u, card.borrowed):
        # 之前只看到了加入提示，无法判定是否是借用卡。重扫整份名单后再选队。
        ctx.log.event("team_card_rescan", unit=u, borrowed=card.borrowed)
        return _scan_fallback(ctx, ed)
    if card is None:
        if ed.fill_seek >= MAX_LIST_SCROLL * 2:
            ctx.log.say(f"      名单上翻了两趟也没看见「{names(ctx, [u])}」：退回整份重扫。")
            return _scan_fallback(ctx, ed)
        _scroll(ctx, seen, ed, ed.fill_seek < MAX_LIST_SCROLL)
        ed.fill_seek += 1
        return False
    if card.selected:                            # 已经盖着对勾了（清空没点干净）：当他已经上场
        ed.fill_i += 1
        ed.fill_seek = 0
        return False
    ed.pool = [(tab, 0, card.cid, u)]
    ed.pending, ed.tries, ed.same, ed.retapped = ("add", card.cid), 0, 0, False
    ed.tap_at = (ed.scrolls, ed.tab_taps)
    ctx.r.tap(seen, card.tap_box, f"上场：{names(ctx, [u])}", card=True)
    ctx.r.pause(BEAT)
    return False


def _scan(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """把名单看全：一屏放得下就只看「全部」，放不下就把五个属性页签各翻到底。看完返回 True。"""
    if ed.tabs is None and not ed.fast_tried:
        ed.fast_tried = True
        if _fastable(ctx):                       # 名单状态里已经有：不用重扫五个页签
            ed.fast, ed.phase = True, "fill"
            return False
    if ed.tabs is None:
        if ts.tab is None:
            _tap_tab(ctx, seen, ed, "all")
            return False
        ed.tabs = ["all"] if ts.one_screen else list(ATTR_TABS)
    if ed.ti >= len(ed.tabs):
        ed.phase = "plan"
        return True
    want = ed.tabs[ed.ti]
    if ts.tab != want:
        _tap_tab(ctx, seen, ed, want)
        return False
    known = {cid for tab, _k, cid, _u in ed.pool if tab == want}
    ed.lent |= {c.cid for c in ts.cards if c.borrowed}
    fresh = [c for c in ts.cards if c.cid not in known]
    for j, c in enumerate(fresh):
        ed.pool.append((want, len(known) + j, c.cid, c.unit))
        if c.selected:
            ed.selected.add(c.cid)
        if c.busy:
            ed.busy.add(c.cid)
    # 一个页签里的人要全部看到：看得见的最下面一行是满的，后面就可能还有，往下翻；翻了以后一张新面孔都没有才算到底
    if ts.row_full and (fresh or not known):
        if ed.scroll < MAX_LIST_SCROLL:
            _scroll(ctx, seen, ed, True)
            return False
        ed.full_tabs.add(want)
    ed.ti += 1
    if ed.ti < len(ed.tabs):
        _tap_tab(ctx, seen, ed, ed.tabs[ed.ti])
        return False
    ed.phase = "plan"
    return True


# ---------------------------------------------------------------- 问判断模块
def _plan(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> None:
    """名单看全了：记下这一局现在有哪些人，问判断模块派谁（一场战斗的一次尝试只问一次），排出要点哪些卡。"""
    s, f = ctx.state, ctx.state.fight
    # 同一个角色在名单上只有一张，要么是自己的、要么是借来的（2026-12-06 用户说的）；借来的按 NPC 版的练度算。
    # 万一同一个角色认成了两张（不该有），用没见过借来图标的那张
    lent = {u: cid for _tab, _k, cid, u in ed.pool if u is not None and cid in ed.lent}
    own = {u: cid for _tab, _k, cid, u in ed.pool if u is not None and cid not in ed.lent}
    units = {**lent, **own}
    unknown = sum(1 for _tab, _k, _cid, u in ed.pool if u is None)
    if ed.boss_tab <= 1:                         # 名单以这里看到的为准（首领战第 2、3 队的名单和第 1 队是同一份）
        s.roster, s.unknown_joins = sorted(units), unknown
        ctx.services.pop("missing_join", None)
        s.borrowed = sorted(set(lent) - set(own))
        eligible = set(ctx.judge.usable_roster(s))
        if f.teams and any(u not in eligible for t in f.teams for u in t):
            ctx.log.say("      复核名单后原队有无法使用的角色，按可用名单重新选队。")
            ctx.log.event("team_reselect", previous=f.teams, deferred=sorted(set(units) - eligible))
            f.teams, f.predicted, f.reason, f.sims, f.kept = [], {}, "", None, False
    if not f.teams and ed.keep == "scan":         # 「普通战斗不换队」：队里是谁先前说不准，看完名单认出来了就不换
        kept = _kept_units(ed, ts)
        if kept and all(ctx.judge.available(u, cid in ed.lent) for _, _, cid, u in ed.pool
                        if cid in (ed.selected - ed.busy)):
            _keep(ctx, None, ts, ed, kept, "看名单认出来的")
        else:
            ed.keep = "no"
            ctx.log.say("      勾了「普通战斗不换队」，但名单上认不全队里这 5 个人是谁：这一场照常换队。")
            ctx.log.event("team_keep", result="unknown", selected=len(ed.selected - ed.busy))
    if not f.teams:
        if not ctx.judge.usable_roster(s):
            halt(ctx, seen, "team_no_cards", "没有可上场的角色，请核对国服数据库、角色识别和本账号练度。")
        if not decide(ctx, ed.full_tabs):
            halt(ctx, seen, "team_no_answer", "判断模块没有给出能上场的队，停下")
    if ed.boss_tab and ed.boss_tab > len(f.teams):
        ed.phase = "done"
        return
    team = f.teams[max(ed.boss_tab, 1) - 1]
    want = {units[u] for u in team if u in units}
    lost = [u for u in team if u not in units]
    if lost:
        ctx.log.say(f"      判断模块要的 {names(ctx, lost)} 在名单上找不到，这几个不上。")
        ctx.log.event("team_card_lost", units=lost)
    # 首领战重打时，上一次编的三队还留在各自的页签里。这一队要的人如果还编在后面的队伍里，名单上那张卡是暗的、写着「队伍3」，
    # 怎么点都上不来（2026-12-02 真机：第 2 队要花音，花音还在上一次的第 3 队里，点了两下对勾不变，停下了）。
    # 先翻到后面把那几队清空，再回来从头编这一队。暗着的卡有时认不出是谁，所以「要的人找不到、名单上又有认不出的暗卡」也这么办。
    held = {cid for cid in ed.busy if cid not in ed.selected}
    blocked = sorted(want & held)
    hidden = bool(lost) and any(u is None and cid in held for _tab, _k, cid, u in ed.pool)
    if ed.boss_tab and (blocked or hidden):
        who = names(ctx, [u for u in team if units.get(u) in blocked]) if blocked else names(ctx, lost)
        if ed.boss_tab < 3 and not ctx.services.get("wiped"):
            ctx.log.say(f"      {who} 还编在后面的队伍里（上一次编的），在这一队点不上来：先把后面的队伍清空，再回来编队伍 {ed.boss_tab}。")
            ctx.log.event("team_wipe", tab=ed.boss_tab, blocked=[u for u in team if units.get(u) in blocked], lost=lost)
            ctx.services["wipe"] = {"origin": ed.boss_tab, "back": False, "clears": 0, "waits": 0}
            ctx.services.pop("edit", None)
            ctx.r.tap(seen, BOX["team.start"], f"队伍{ed.boss_tab + 1}（先去把后面的队伍清空）")
            ctx.r.pause(BEAT + 0.3)
            return
        if blocked:
            ctx.log.say(f"      {who} 编在别的队伍里，点不上来，这几个不上。")
            ctx.log.event("team_card_held", units=[u for u in team if units.get(u) in blocked])
            want -= set(blocked)
    members = sum(1 for m in ts.members if m is not None)
    if members != len(ed.selected - ed.busy):    # 成员栏里有名单上没对上的人：全请下去重新上
        ed.phase = "clear"
        ed.selected.clear()
        return
    order = {cid: (ed.tabs.index(tab), k) for tab, k, cid, _u in ed.pool}
    by_place = lambda cid: order[cid]            # noqa: E731  同一个页签、同一屏里的放一起点，少翻
    drop = sorted(ed.selected - want, key=by_place)
    # 换掉大部分人的时候，一个一个换反而慢：名单每换掉一个人就复位回「全部」，下一张卡又得重切一次属性页签
    # （实测一次编队 223 下点击里多数是这么来回切的）。成员栏里点一下就下场、不用切页签，
    # 所以干脆清空重编 —— 清完下次进 _plan 时 want 里的人都还没上，正好一次上齐。
    # 只在要换 4 个以上时才这么做：只换一两个的话，清空再上反而多点了。
    if len(drop) >= 4 and members >= 4:
        ctx.log.say(f"      这一队要换掉 {len(drop)} 个人，先点成员栏把人全请下去再重上，省得每换一个人都重新切属性页签。")
        ctx.log.event("team_refill", drop=len(drop), members=members)
        ed.phase = "clear"
        ed.selected.clear()
        return
    ed.queue = [("drop", c) for c in drop] + [("add", c) for c in sorted(want - ed.selected, key=by_place)]
    ed.phase = "apply"


def _forced_teams(ctx: Ctx) -> list[list[int]]:
    """开发用：tools/dev/force_teams.json 里指定的队（[[角色编号 ×5], …]；文件不在、是空列表、发布版里没有 tools/dev 都等于没有）。
    只上这一局名单里有的人；一个都对不上就当没写。"""
    try:
        raw = json.loads((paths.PROJECT_ROOT / "tools" / "dev" / "force_teams.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    have = set(ctx.judge.usable_roster(ctx.state))
    teams = [[int(u) for u in t if int(u) in have][:5] for t in raw if isinstance(t, list)]
    return [t for t in teams if t][:3]


def pre_boss(ctx: Ctx) -> None:
    """进入区域 3、区域 5 以后（2026-12-04 你定的节点）：趁道中空闲，后台用现在手上的角色提前把这一层的首领算一遍（完整方法），
    打它的时候直接用算好的，省掉首领判断的时间。每回到地图看一次：名单、遗物、金币变了就换成新局面接着算（上一个局面的好队带过去）。
    区域 3 首领打完了不再算；最终首领只在勾了「使用门票」时算（不用门票不打它，白算）；首领是谁开局没看到就不算。"""
    s = ctx.state
    if ctx.judge is None or s.area not in (3, 5) or s.ended or s.retreat:
        return
    if s.area == 3 and s.wins.get("boss", 0) >= 1:
        return
    if s.area == 5 and not ctx.opts.spend:
        return
    note = ctx.judge.pre_boss(s, single=bool(ctx.opts.boss3) and s.area == 3)
    if note:
        ctx.log.say(f"      {note}")


def pre_marks(ctx: Ctx) -> None:
    """下一格是连结印记格子（2026-12-05 你要的）：趁道中，后台按现在的名单、遗物、金币先把五个属性的随机印记 ×3 都模拟一遍，
    到了「获得道具的机会」直接从给的三个里选，不再当场花判断时间。局面没变就不重复算。"""
    s = ctx.state
    if ctx.judge is None or s.ended or s.retreat or not hasattr(ctx.judge, "pre_marks"):
        return
    note = ctx.judge.pre_marks(s)
    if note:
        ctx.log.say(f"      {note}")


def is_single(ctx: Ctx) -> bool:
    """这一场是不是只要一队的方案（区域 3 首领，勾了「第三层首领一队过不了就重开」）。"""
    s, f = ctx.state, ctx.state.fight
    return f.kind == "boss" and s.area <= 3 and ctx.opts.boss3


def decide(ctx: Ctx, full_tabs: set[str] | None = None) -> bool:
    """问判断模块这一场（这一次打）派谁，记到这一场上。返回 False = 判断模块给不出队（输过的都排除以后凑不出别的了）。"""
    s, f = ctx.state, ctx.state.fight
    forced = _forced_teams(ctx)
    if forced:
        # 只在开发时：tools/dev/force_teams.json 里写了队伍（校准引擎时要拿指定的队去打，好和模拟逐项对），这一次就上它，不问判断模块
        f.teams, f.predicted, f.sims, f.reason = forced, {}, None, "测试指定的队（tools/dev/force_teams.json）"
        ctx.log.say(f"      ！这一场用测试指定的队（tools/dev/force_teams.json），没有问判断模块："
                    + "；".join(f"第 {i + 1} 队 {names(ctx, t)}" for i, t in enumerate(forced)))
        ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=f.teams, predicted={}, forced=True)
        return True
    ans = ctx.judge.team(s, single=is_single(ctx))
    if not ans.teams:
        ctx.log.say(f"      判断模块给不出能上场的队：{ans.reason or '没有说理由'}")
        ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=[], lost=f.lost, reason=ans.reason)
        return False
    eligible = set(ctx.judge.usable_roster(s))
    if any(not t or not set(t) <= eligible for t in ans.teams):
        ctx.log.say("      候选队中有不可用的角色，先核对名单。")
        return False
    f.teams, f.predicted, f.sims, f.reason = [list(t) for t in ans.teams], dict(ans.predicted), ans.sims, ans.reason
    if set(s.roster) - eligible:
        f.predicted["暂缓角色"] = sorted(set(s.roster) - eligible)
    f.predicted.update({"选队秒": ans.seconds, "实际方法": ans.method, "搜索模式": ctx.opts.search_mode,
                         "评分来源": ctx.opts.prior_mode, "性能档": ctx.opts.perf,
                         "得分策略": getattr(ctx.opts, "score_mode", "original"),
                         "国服库": getattr(getattr(ctx.judge, "gd", None), "version", "")})
    who = "；".join(f"第 {i + 1} 队 {names(ctx, t)}" for i, t in enumerate(f.teams)) if len(f.teams) > 1 else names(ctx, f.teams[0])
    unknown = s.unknown_joins
    lent = len(getattr(s, "borrowed", []) or [])
    ctx.log.say(f"      名单 {len(s.roster)} 人" + (f"（其中 {lent} 个是借来的，按借来的练度算）" if lent else "")
                + (f"（另有 {unknown} 张卡没认出来，不上场）" if unknown else "")
                + f"。这一场（第 {f.attempt + 1} 次打）判断模块（{ans.method}）派：{who}。" + ("（认不出是哪一关，用的是这一层的通用队）" if ans.generic else ""))
    limit = _think_limit(ctx, f.kind)
    took = float(ans.seconds or 0.0)
    over = limit is not None and took > limit
    if limit is not None:
        ctx.services.setdefault("judge_times", []).append(
            {"kind": f.kind, "area": s.area, "seconds": round(took, 2), "limit": limit, "method": ans.method, "attempt": f.attempt})
    timing = f"判断用了 {took:.1f} 秒" + ("" if limit is None else f"（超过了 {limit:g} 秒的时限）" if over else f"（限 {limit:g} 秒）")
    ctx.log.say(f"      预计{'能赢' if ans.predicted.get('赢') else '打不过'}，用时 {ans.predicted.get('用时秒', '？')} 秒；比了 {ans.sims} 组，{timing}。{ans.reason}")
    if ans.spare:
        ctx.log.say(f"      最后 {ans.spare} 队是保险队：判断模块的方案没用到它们，万一真打起来前面没打死，它们接着上。")
    if full_tabs:
        ctx.log.say(f"      注意：「{'、'.join(TAB_CN[t] for t in sorted(full_tabs))}」页签翻了 {MAX_LIST_SCROLL} 屏还没到底，后面可能还有没看到的角色。")
    ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=f.teams, predicted=f.predicted,
                  sims=ans.sims, generic=ans.generic, roster=len(s.roster), borrowed=lent, unknown=unknown, lost=f.lost, seconds=ans.seconds, spare=ans.spare,
                  method=ans.method, limit=limit, over=over)
    return True


# ---------------------------------------------------------------- 普通战斗不换队（2026-12-06 16:06 用户要的）
def _hands(ctx: Ctx) -> int:
    """你手动操作过模拟器几次（工具停手让你的、请你手动点过去的都算）：和记队伍那时候不一样了，就说明画面被你动过。"""
    h = getattr(ctx.r, "hands", None)
    return len(getattr(h, "waits", None) or []) + len(getattr(ctx.r, "hand_asks", None) or [])


def _team_now(ctx: Ctx) -> list[int] | None:
    """单队的「队伍编组」里现在是谁：这一局里工具自己编好的、5 个人、之后你没动过模拟器；说不准返回 None。"""
    s = ctx.state
    if not s.team_now or len(s.team_now) != 5 or s.team_now_hands != _hands(ctx):
        return None
    return list(s.team_now) if all(ctx.judge.available(u, u in s.borrowed) for u in s.team_now) else None


def _remember_team(ctx: Ctx, members: int) -> None:
    """单队开打前记下队里是谁：派的人都上了（成员栏的人数对得上）才记，对不上记「不知道」。"""
    s, f = ctx.state, ctx.state.fight
    team = list(f.teams[0]) if f.teams and f.teams[0] else []
    s.team_now = team if team and members == len(team) else None
    s.team_now_hands = _hands(ctx)


def _keep_check(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """勾了「普通战斗不换队」：普通战斗第一次打、成员栏里已经有 5 个人，就不换人。极难、首领战、输过一次的、队里不到 5 个人：照常换队。
    返回 False = 这一眼已经处理了（再看一眼，或者已经点了），调用的人直接返回。"""
    f = ctx.state.fight
    if not (ctx.opts.keep_team and ts.boss_tab == 0 and f.kind == "normal" and f.attempt == 0 and not f.lost and not f.teams):
        ed.keep = "no"
        return True
    members = sum(1 for m in ts.members if m is not None)
    if members < 5 and ed.keep_looks < KEEP_LOOKS:
        ed.keep_looks += 1
        ctx.r.pause(0.4)
        return False
    if members < 5:
        ed.keep = "no"
        ctx.log.say(f"      勾了「普通战斗不换队」，但队伍里只有 {members} 个人：这一场照常换队。")
        ctx.log.event("team_keep", result="short", members=members)
        return True
    known = _team_now(ctx)
    if known is None or not _same_members(ts, known, known):
        ed.keep = "scan"
        ctx.log.say("      勾了「普通战斗不换队」，队伍里有 5 个人，但说不准是谁（不是这一局里我编的，或者你动过模拟器）：先看一遍名单认出来再定。")
        return True
    _keep(ctx, seen, ts, ed, known, "上一场编好的队")
    return False


def _kept_units(ed: Edit, ts: TeamScreen) -> list[int] | None:
    """看完名单：盖着对勾的正好 5 张、都认得出是谁，成员栏也是 5 个人，返回这 5 个人；不然 None。"""
    by_cid = {cid: u for _t, _k, cid, u in ed.pool}
    units = [by_cid.get(c) for c in sorted(ed.selected - ed.busy)]
    members = sum(1 for m in ts.members if m is not None)
    if members == 5 and len(units) == 5 and None not in units and len(set(units)) == 5:
        return [int(u) for u in units]
    return None


def _keep(ctx: Ctx, seen: Seen | None, ts: TeamScreen, ed: Edit, units: list[int], how: str) -> None:
    """这一场就用队里现在这 5 个人：记到这一场上（输了算这一队输过的，重打时问判断模块排除它），不问判断模块、不点卡。
    首领战编队时自动装备过特别装备：这一队身上的可能被拿走了，先重新自动装备一次（勾了「编完队自动装备特别装备」才装）。
    seen 不是 None：直接接着走（点特别装备或者「战斗开始」）；是 None（看名单那条路上）：编队的后半段接着走。"""
    s, f = ctx.state, ctx.state.fight
    f.teams, f.predicted, f.sims, f.kept = [list(units)], {}, None, True
    f.reason = f"普通战斗不换队：沿用{how}"
    redo = bool(ctx.opts.equip) and s.ex_moved
    ed.keep, ed.changed = "kept", redo
    ctx.log.say(f"      普通战斗不换队（勾了这一项）：队伍里已经有 5 个人（{names(ctx, units)}，{how}），不问判断模块、不换人，直接开打"
                + ("；首领战编队时自动装备过特别装备，这一队身上的可能被拿走了，先重新自动装备一次" if redo else "") + "。输了再换队。")
    ctx.log.event("team_keep", result="kept", how=how, team=list(units), reequip=redo, area=s.area)
    st = ctx.services.get("keep_stats")
    if isinstance(st, dict):
        st["kept"] = st.get("kept", 0) + 1
    if seen is not None:
        ed.phase = "done"
        _finish(ctx, seen, ts, ed, True)


THINK_KIND = {"normal": "普通战斗", "extreme": "极难战斗", "boss": "首领战"}


def _think_limit(ctx: Ctx, kind: str | None) -> float | None:
    """这一种战斗的判断时限（秒）：选项里的判断时间 / 首领判断时间（run.py 已经照它设给判断模块）。"""
    what = THINK_KIND.get(kind or "")
    if what is None:
        return None
    try:
        return float(ctx.opts.judge_seconds()[what])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 点卡
def _visible(ts: TeamScreen, cid: int) -> ListCard | None:
    return next((c for c in ts.cards if c.cid == cid), None)


def _place(ed: Edit, cid: int) -> tuple[str, int]:
    return next((tab, k) for tab, k, c, _u in ed.pool if c == cid)


def _seek(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, cid: int) -> bool:
    """这张卡现在看不见：看现在看得见的是第几行，往它那一行翻。返回 False = 翻了好多次还是找不到，放弃这张卡。"""
    ed.seek += 1
    if ed.seek > MAX_SEEK:
        return False
    tab, seq = _place(ed, cid)
    boss = ed.boss_tab > 0
    seqs = [k for t, k, c, _u in ed.pool if t == tab and _visible(ts, c) is not None]
    if not seqs:                                 # 一张认识的卡都没看见：往下翻一行试试，再不行放弃
        if ed.seek > 3:
            return False
        _scroll(ctx, seen, ed, True, ROW_STEP[boss])
        return True
    lo, hi, row = min(seqs) // COLS, max(seqs) // COLS, seq // COLS
    down = row > hi
    if not down and lo == 0:                     # 第一行已经看得见了还没找到：不再往上拉（会拉出搜索框）
        return False
    rows = (row - hi) if down else max(1, lo - row)
    at = (tab, down, lo, hi)
    if ed.seek_at == at:                         # 上一下拖完看得见的还是那几行：那一下没拖动，换成只拖一行
        rows = 1
    ed.seek_at = at
    _scroll(ctx, seen, ed, down, max(1, rows) * ROW_STEP[boss])
    return True


def _check_pending(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """刚点的那一下成了没有。成了返回 True；还在等返回 False。
    - 认得出那张卡：看它的对勾。几眼不变补点一次，补点完还不变才停。
    - 认不出那张卡、但下面「当前的成员」那一栏多了（下场是少了）一个人：也算成了。成员栏和我们记的人数对着数，不用点之前那一眼。
      认得出那张卡的时候只看对勾：卡上没变、成员栏却变了，说明点到了别的卡，不能算成。
    - 认不出那张卡：刚点完卡上闪一圈光，盖住头像，慢电脑上闪得久。名单点完以后没翻过，卡就还在原处：原地等，不去翻名单
      （2026-12-05 玩家那台：闪光第三眼还没完，旧的做法去「名单往上翻」，把卡翻出了屏幕，再看一眼没找到就停了，
      停的理由还写成「对勾一直没有变化」）。名单翻过了才按它在第几行翻回去找。"""
    act, cid = ed.pending
    want = act == "add"
    tab, _k = _place(ed, cid)
    if ts.tab != tab:
        _tap_tab(ctx, seen, ed, tab)
        return False
    card = _visible(ts, cid)
    members = sum(1 for m in ts.members if m is not None)
    if card.selected == want if card is not None else members == len(ed.selected - ed.busy) + (1 if want else -1):
        ed.pending, ed.tries, ed.same, ed.changed = None, 0, 0, True
        (ed.selected.add if want else ed.selected.discard)(cid)
        return True
    ed.tries += 1
    if card is None:
        if (ed.scrolls, ed.tab_taps) != ed.tap_at:   # 点完以后名单翻过：卡不一定还在屏幕上，翻回它那一行找（翻找有自己的上限）
            if not _seek(ctx, seen, ts, ed, cid):
                halt(ctx, seen, "team_card_lost", "刚点的那张卡在名单上找不到了，停下")
            return False
        if ed.tries <= GLOW_LOOKS:
            ctx.r.pause(0.5)
            return False
        halt(ctx, seen, "team_card_hidden", f"刚点的那张卡等了 {GLOW_LOOKS} 眼还认不出来，下面「当前的成员」那一栏也没变，停下")
    ed.same += 1
    if ed.same <= CHECK_WAITS:
        ctx.r.pause(0.4)
        return False
    if not ed.retapped:
        ed.retapped, ed.tries, ed.same, ed.tap_at = True, 0, 0, (ed.scrolls, ed.tab_taps)
        ctx.r.tap(seen, card.tap_box, f"再点一次（刚才那一下{'没上场' if want else '没下场'}）", card=True)
        ctx.log.event("team_retap", act=act, unit=next(u for _t, _k, c, u in ed.pool if c == cid))
        ctx.r.pause(BEAT)
        return False
    halt(ctx, seen, "team_tap_no_effect", "点了名单里的角色，对勾一直没有变化（补点过一次），停下")
    return False


def _apply(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """照排好的顺序一张一张点。全点完返回 True。"""
    if ed.pending is not None and not _check_pending(ctx, seen, ts, ed):
        return False
    if not ed.queue:
        ed.phase = "done"
        return True
    act, cid = ed.queue[0]
    tab, _k = _place(ed, cid)
    unit = next(u for _t, _k2, c, u in ed.pool if c == cid)
    if ts.tab != tab:
        _tap_tab(ctx, seen, ed, tab)
        return False
    card = _visible(ts, cid)
    if card is None:
        if not _seek(ctx, seen, ts, ed, cid):
            ctx.log.shot(seen.img, "team_card_lost", png=True)
            ctx.log.say(f"      名单里找不到刚才看到的那张卡了（{ctx.eyes.names.name(unit)}），这一个不{'上' if act == 'add' else '下'}了，接着弄别的。")
            ctx.log.event("team_card_lost", units=[unit], act=act)
            ed.queue.pop(0)
            ed.seek, ed.seek_at = 0, None
        return False
    ed.seek, ed.seek_at = 0, None
    first = act == "add" and ed.added == 0       # 上场要「想一想」的只有这一队的第一个人，后面几个是接着点
    if ctx.r.tap(seen, card.tap_box, f"{'上场' if act == 'add' else '下场'}：{ctx.eyes.names.name(unit)}", think=first, card=True) != "changed":
        ed.queue.pop(0)
        ed.pending, ed.tries, ed.same, ed.retapped, ed.tap_at = (act, cid), 0, 0, False, (ed.scrolls, ed.tab_taps)
        ed.added += act == "add"
    ctx.r.pause(BEAT)
    return False


# ---------------------------------------------------------------- 队伍定了
def _finish(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, fill: bool) -> None:
    """这一队定了：换过人就自动装备一次（勾了的话），然后翻到下一队，或者开打。"""
    f = ctx.state.fight
    cur = _cur_team(f, ed)
    members = sum(1 for m in ts.members if m is not None)
    # 这一队「应该」有几个人：判断模块给的人里，名单上真有的那几个（开局只有 3 个人时就是 3，
    # 借不到 / 被别队占着的本来就不再上，别按 5 去补）。
    if fill and not cur:
        # 这一页没有对应的名单（首领战只有两份 / 台账是空的）：编不出来也不该拿别的队名单去凑（评审 neon）
        halt(ctx, seen, "team_oob", f"队伍 {max(ed.boss_tab, 1)} 这一页没有可用的名单，停下")
    if fill and any(not ctx.judge.available(u, u in ctx.state.borrowed) for u in cur):
        halt(ctx, seen, "team_unavailable", "编队中的角色缺少当前练度，已在开战前停止，请核对账号和国服库。")
    avail = [u for u in cur if u in set(ctx.state.roster)]
    need = min(5, len(avail)) if avail else 0
    if fill and cur and not need:
        ctx.log.event("team_need", cur=list(cur), roster=len(ctx.state.roster))
    if fill and members == 0:
        if ed.fast_same and not ed.changed and ed.short_refill < SHORT_FIX and need:
            # 「一模一样就不点」判断错了：成员栏其实是空的（首领战编队页每次都是空的）。老老实实照名单补上。
            # 必须把 phase 退回 "fill"：外层 on_team 是按 phase 派发的，停在 "done" 的话下一帧又进这儿（评审 neon）。
            ed.short_refill += 1
            _redo_whole(ctx, ed, cur, "", "empty")
            ctx.log.say("      成员栏其实是空的（刚才以为不用点）：照名单把这几个人补上。")
            ctx.log.event("team_fast_same", result="empty")
            return
        ed.empty_waits += 1
        if ed.empty_waits <= EMPTY_WAITS:
            ctx.r.pause(0.5)
            return
        if need and ed.short_refill < SHORT_FIX:
            # 等够了几眼还是空的：不是「不用点」，是刚才那几下没生效：再照名单补一次（评审 neon）
            ed.short_refill += 1
            _redo_whole(ctx, ed, cur, "", "empty_retry")
            ctx.log.say("      成员栏等了半天还是空的：照名单再补一次。")
            return
        halt(ctx, seen, "team_empty", "队伍编组里一个能上场的角色都没有，停下")
    if fill and need and members < need:
        # 防呆：说好了要 5 个人，成员栏里却只有几个人（2026-12-08 真机出过一次「战斗开始（1 人）」——
        # 差异编辑退回整栏重编时只补了差的那一个）。补编 SHORT_FIX 次还不够就停：绝不带着半队人去开打（评审 astra）。
        if ed.short_refill < SHORT_FIX:
            ed.short_refill += 1
            _redo_whole(ctx, ed, cur, "", "short")
            ctx.log.say(f"      成员栏只有 {members} 个人（这一队该上 {need} 个）：先补编，别拿半队人去打。")
            ctx.log.event("team_short", members=members, need=need, tries=ed.short_refill)
            return
        halt(ctx, seen, "team_short",
             f"这一队该上 {need} 个人，成员栏里只有 {members} 个，补编了 {ed.short_refill} 次还是补不齐，停下")
    back = ed.boss_tab > 0 and ctx.opts.equip and (_teams_wanted(ctx) or 0) > 1   # 几队接力：编队 1→2→3，EX 倒着装 3→2→1（后装的会拿走前面队伍身上的 EX，队伍 1 最后装、装备最好）
    if fill and ed.changed and not ed.equipped and ctx.opts.equip and not back:
        why = "首领战编队时动过特别装备" if ed.keep == "kept" else "队伍换过人"
        tap_key(ctx, seen, "team.equip", f"特别装备（{why}，重新自动装备一次）")
        return
    if back and fill and ed.changed and members:
        eb = ctx.services.get("equip_back")
        if eb is None or eb.get("fight") is not f:
            eb = ctx.services["equip_back"] = {"fight": f, "todo": set(), "done": set(), "dir": "", "taps": 0}
        eb["todo"].add(ed.boss_tab)
    # 首领战的编队页有三个，右下角那个按钮只有最后一队（队伍 3）才是「战斗开始」，队伍 1、2 上都是「队伍 N+1」。
    # 2026-12-08 实测：只编 1 队时在队伍 1 上点它，翻到了队伍 2；外层再点又翻到队伍 3，白等 25 + 15 秒才开打（9 场首领战全是这样，83 秒/局）。
    # 想开打就一路翻到队伍 3，再在队伍 3 上点「战斗开始」（队伍 2、3 空着照样能打，游戏自己写着「即使有未编组的队伍，也可以进行挑战」）。
    if 0 < ed.boss_tab < 3:
        if fill and ed.boss_tab == 1 and members:
            ctx.services["first_team"] = f      # 队伍 1 编好了：后面翻到队伍 2/3 时别被「先回队伍 1」那条规矩拉回去重编一遍
        what = f"队伍 {ed.boss_tab}：{f'{members} 人' if fill else '留空'}"
        label = f"队伍{ed.boss_tab + 1}（{what}；翻到队伍 3 才有「战斗开始」）"
        if ctx.r.tap(seen, BOX["team.start"], label) != "changed":
            ctx.services.pop("edit", None)
        ctx.r.pause(BEAT + 0.3)
        return
    eb = ctx.services.get("equip_back")
    if back and eb is not None and eb.get("fight") is f and eb["todo"] - eb["done"]:
        eb["dir"] = "back"
        todo = "、".join(f"队伍 {k}" for k in sorted(eb["todo"], reverse=True))
        ctx.log.say(f"      几队都编好了：EX 倒着装（{todo}），队伍 1 最后装、装备最好；装完翻回队伍 3 开打。")
        ctx.log.event("equip_back", todo=sorted(eb["todo"], reverse=True))
        _equip_back(ctx, seen, ts, eb)
        return
    _start_battle(ctx, seen, ed.boss_tab, members)


def _start_battle(ctx: Ctx, seen: Seen, boss_tab: int, members: int) -> None:
    """点「战斗开始」。首领战只有队伍 3 那一页才有这个按钮（队伍 1、2 的右下角是「队伍 N+1」），
    所以一律先翻到队伍 3 再点；队伍 2、3 空着也能开打。"""
    f = ctx.state.fight
    if _hold_before_start(ctx, seen):
        return
    if not f.teams and not (ctx.opts.keep_team and boss_tab == 0 and f.kind == "normal"):
        # 这一场根本没问过判断模块就要点「战斗开始」：只可能是「战斗准备」上连点了两下「挑战」，第二下穿透到编队页的
        # 「战斗开始」（ready.fight 与 team.start 两块坐标几乎重合）。2026-12-10 真机：第一层第二场只上 3 个人、
        # 用的是上一场留下的旧队。这里绝不点，取消回地图重走这一格。
        n = int(ctx.services.get("start_blocked", 0)) + 1
        ctx.services["start_blocked"] = n
        ctx.log.event("start_blocked", battle=f.kind, enemy=f.enemy, members=members, tries=n)
        if n > 2:
            halt(ctx, seen, "start_no_plan",
                 f"连着 {n} 次走到「战斗开始」都没有编队方案（战斗准备上的点击穿透没恢复），停下存图")
        ctx.log.say(f"      这一场还没问过判断模块（队是空的，成员栏里这会儿是 {members} 人）：不点「战斗开始」，先取消回地图重走这一格。")
        tap_key(ctx, seen, "team.cancel", "取消（没编过队，不拿旧队开打）")
        return
    if not boss_tab:
        _remember_team(ctx, members)
    n_teams = _teams_wanted(ctx) if boss_tab else None
    label = (f"战斗开始（首领战，队伍 {boss_tab}：{members} 人；这一场只编了 {n_teams} 队）" if boss_tab and n_teams
             else f"战斗开始（首领战，队伍 {boss_tab}：{members} 人）" if boss_tab
             else f"战斗开始（{members} 人）")
    changed = ctx.r.tap(seen, BOX["team.start"], label) == "changed"
    ctx.services["starting"] = {"at": time.time(), "tab": boss_tab, "tries": 0}    # 读盘期间别再点（见 on_team 的 START_GUARD）
    if not changed:
        f.started = time.time()
        reset(ctx)
        # 首领战读盘慢：2026-12-08 实测点完「战斗开始」到战斗画面出来要十几秒，按默认 8 秒等会把「还没进战斗」当成没点成，
        # 于是又点一下、再点一下（一局白扔 17 秒，第二三下还落在战斗画面上）。这里放宽到 25 秒。
        ctx.r.wait_leave(seen.page, 25.0 if boss_tab else 12.0)


EQUIP_BACK_TAPS = 24          # 倒着装 EX 这一段最多点这么多下（装三队 + 来回翻页），再多就停
TAB_SETTLE = 2.0              # 点了翻页以后这么久之内画面上还是原来那一队：当成还没翻过去，等一等，不再点


def _equip_back(ctx: Ctx, seen: Seen, ts: TeamScreen, eb: dict) -> None:
    """几队接力、人都编好以后：从队伍 3 往回逐队自动装备 EX（2026-12-04 你定的：编队按 1 2 3，装备按 3 2 1，保证 1 队装备最好），
    装完翻回队伍 3 点「战斗开始」。只在队伍 2、3 上点左边那个按钮（队伍 1 上那个位置是「取消」）。"""
    tab = ts.boss_tab
    ctx.keep_going()
    if eb.get("expect") is not None and tab != eb["expect"] and time.time() - eb.get("at", 0.0) < TAB_SETTLE:
        ctx.r.pause(0.3)                         # 刚点了翻页，画面还没翻过去
        return
    eb["expect"] = None
    ed = ctx.services.get("edit")
    if eb.get("pending") == tab and ed is not None and ed.boss_tab == tab and ed.equipped:
        eb["done"].add(tab)                      # 这一队装好了（「装备确定」/ 没变化点了「取消」回来）
        eb["pending"] = None
    eb["taps"] += 1
    if eb["taps"] > EQUIP_BACK_TAPS:
        halt(ctx, seen, "equip_back_stuck", "几队接力倒着装 EX，来回点了很多下还没装完，停下")
    if eb["dir"] == "back":
        if tab in eb["todo"] and tab not in eb["done"]:
            if ed is None or ed.boss_tab != tab or eb.get("pending") != tab:
                ctx.services["edit"] = Edit(tab, phase="done", changed=True)
                eb["pending"] = tab
            tap_key(ctx, seen, "team.equip", f"特别装备（队伍 {tab}：EX 倒着装，队伍 1 最后装）")
            return
        if tab >= 2 and any(k < tab and k not in eb["done"] for k in eb["todo"]):
            ctx.r.tap(seen, BOX["team.cancel"], f"队伍{tab - 1}（EX 倒着装：回到队伍 {tab - 1}）")
            eb["expect"], eb["at"] = tab - 1, time.time()
            ctx.r.pause(BEAT + 0.3)
            return
        eb["dir"] = "fwd"
        ctx.log.event("equip_back_done", done=sorted(eb["done"], reverse=True))
    if tab < 3:
        ctx.r.tap(seen, BOX["team.start"], f"队伍{tab + 1}（EX 装好了，翻回队伍 3 开打）")
        eb["expect"], eb["at"] = tab + 1, time.time()
        ctx.r.pause(BEAT + 0.3)
        return
    members = sum(1 for m in ts.members if m is not None)
    ctx.services.pop("equip_back", None)
    _start_battle(ctx, seen, tab, members)


def _hold_before_start(ctx: Ctx, seen: Seen) -> bool:
    """测试用（选项 pause = 3，只在测试版起作用）：队伍编好、特别装备也装好了，点「战斗开始」之前等你回答。
    这段时间你（或者 Claude）可以去看 EX 装备、遗物（只看不改），看完让画面回到这个队伍编组，再回答 y；回答 q 就停下。
    每场只等一次；回答以后重新看一眼画面再接着走（画面不是队伍编组就照平常的规矩处理）。"""
    if int(getattr(ctx.opts, "pause", 0) or 0) != 3 or not paths.devmode():
        return False
    f = ctx.state.fight
    if ctx.services.get("start_held") is f:
        return False
    ctx.services["start_held"] = f
    ctx.log.shot(seen.img, "hold_start", png=True)
    ctx.log.event("hold_start")
    ans = console.ask("  测试用：队伍编好了，马上就点「战斗开始」。要看 EX 装备、遗物的话现在去看（只看不改，看完让画面回到这个队伍编组），"
                      "回答 y 接着开打，回答 q 停下：", "y")
    if ans.strip().lower() in ("q", "n", "不", "停"):
        raise Stopped("测试用的「开打前等一等」：你回答了不开打")
    ctx.log.say("      （测试）回答了继续：重新看一眼画面再点「战斗开始」")
    ctx.keep_going()
    return True


# ---------------------------------------------------------------- 特别装备
def on_equip(ctx: Ctx, seen: Seen) -> None:
    """「特别装备设定」：点「自动装备」→ 确认 →「装备确定」。自动装备的结果和现在穿的一样时「装备确定」是灰的，只能点「取消」回去。"""
    ed = ctx.services.get("edit")
    if not ctx.services.get("auto_equipped"):
        ctx.log.shot(seen.img, "ex_before", png=True)   # 自动装备前后各存一张：核对自动装备把哪件装到了谁身上（开发记录「EX 装备自动装备」）
        tap_key(ctx, seen, "equip.auto", "自动装备")
        return
    ctx.log.shot(seen.img, "ex_after", png=True)
    lit = ctx.eyes.button_lit(seen.img, BOX["equip.ok"])
    key, label = ("equip.ok", "装备确定") if lit else ("equip.cancel", "取消（装备没有变化，「装备确定」是灰的）")
    if tap_key(ctx, seen, key, label) != "changed":
        ctx.services.pop("auto_equipped", None)
        if ed is not None:
            ed.equipped = True
        # 首领战的几队装过：单队那几个人身上的特别装备可能被拿走了；单队自己装过：又是装好的（「普通战斗不换队」沿用那一队时看这个）
        ctx.state.ex_moved = (ed is not None and ed.boss_tab > 0) or ctx.services.get("equip_back") is not None


def on_autoequip(ctx: Ctx, seen: Seen) -> None:
    """「自动特别装备设定」：照玩家在游戏里选好的来（四个优先属性值按什么排、勾不勾那个勾都跟着玩家，2026-12-06 用户定），直接点「确认」。
    每次运行第一次见到时把选的是什么读出来写进记录（只读不改；以前不是四个「稀有度」就停下，玩家选了别的排序就卡住）。"""
    if not ctx.services.get("autoequip_checked"):
        ctx.services["autoequip_checked"] = True
        if ocr.available():
            norm = to_norm(seen.img)
            items = [(str(t), tuple(int(v) for v in b), float(sc)) for t, b, sc in ocr.read_items(norm) if float(sc) >= 0.5]
            got = EXS.autoequip_settings(norm, items)
            ctx.log.say(f"      「自动特别装备设定」照你在游戏里选的来：{EXS.describe_autoequip(got)}。")
            ctx.log.event("autoequip_settings", rows=got["rows"], other=got["other"])
        else:
            ctx.log.say("      「自动特别装备设定」照你在游戏里选的来（读字的组件没装好，没读出选的是什么）。")
    if tap_key(ctx, seen, "autoequip.ok", "确认（自动装备，照你选的设定）") != "changed":
        ctx.services["auto_equipped"] = True


UNIT_INFO_MAX = 6            # 编一次队里「角色详情」最多关这么多次，再弹就停下


def on_unit_info(ctx: Ctx, seen: Seen) -> None:
    """「角色详情」：编队时点名单里的人被游戏当成了长按（2026-12-04 真机：按了 0.15 秒也弹出来过）。
    点「确认」关掉，回到「队伍编组」；那一下没上场，编队那边会看出来再点一次。离开「队伍编组」时计数清零（见 reset）。"""
    n = ctx.services.get("unit_info", 0) + 1
    ctx.services["unit_info"] = n
    ctx.log.event("unit_info_closed", n=n)
    if n > UNIT_INFO_MAX:
        raise Halt(f"编这一次队，「角色详情」已经关了 {UNIT_INFO_MAX} 次还在弹，停下（点名单里的人老被当成长按）")
    tap_key(ctx, seen, "unit_info.ok", "确认（关掉「角色详情」：刚才点人被当成了长按）")


PAGES = {
    "dlg_unit_info": Page(on_unit_info),
    "dlg_team": Page(on_team, same_limit=90),
    "dlg_sort": Page(on_sort, stage=INSIDE, same_limit=6),
    "dlg_equip": Page(on_equip, stage=INSIDE),
    "dlg_autoequip": Page(on_autoequip, stage=INSIDE),
}
