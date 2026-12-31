"""看全图。每层记录格子和连线，确认要继续走才拖回起点。

蓝叠 ADB 优先用停稳后的两张图核对重叠列。有歧义则回发光列重扫。
常规模式在拖动过程中逐帧跟踪：
所有列都隔 350 像素排着，量“列的横坐标对 350 取余”前后差多少，就知道地图实际挪了多少
（拖多远、有没有惯性、是不是到头了，都不用猜）。每停下来一次，就把这一屏看到的格子和连线记进地图。

真机上在区域 5 的最后一拖停过一次：画面里只剩一格商店和首领的大平台，拖动中的模糊画面上量不出余数
（22 次里丢了 8 次），当时的规矩是“丢得多就停”。现在改成：
  1. 中间丢了几次不要紧，重新量到的时候按丢之前的速度推一下这一段挪了几整列；
  2. 停稳以后拿这一屏看到的列和已经记下的地图对一遍（这一拖之前最右边那列，拖完一定还在画面里）：
     只有一种挪法对得上才往下走，对不上、或者两种都说得通，才停。
"""
from __future__ import annotations

import time
from typing import Callable

import numpy as np

from longniang_pcr.maze import route as RO
from longniang_pcr.maze.route import KIND_NAMES, AreaMap
from longniang_pcr.ops.runner import Halt, Runner, Seen
from longniang_pcr.ops.vision import routes as RT
from longniang_pcr.ops.vision import tiles as TL
from longniang_pcr.sim.maze_rules import COLUMNS

HOME_X = 290                # 平时人物所在那一列的横坐标
MAX_DRAGS = 7
BACK_STEP = 700.0           # 拖回原位时一次最多拖这么远（一下拖太远容易跟丢）
HOME_TRIES = 8              # 看发光的格子拖回原位：最多拖几次


class _UncertainDrag(Halt):
    """拖动没有生效或画面不能唯一定位。放弃这次结果，回发光列后只重扫一次。"""


class Tracker:
    """边拖边量地图挪了多少（向左为正）。"""

    def __init__(self, runner: Runner, img: np.ndarray):
        self.r = runner
        self.phase = TL.grid_phase(runner.book, img)
        self.total = 0.0
        self.lost = 0
        self.ticks = 0
        self.biggest = 0.0
        self.img = img
        self.gap = 0                                 # 连着几次没量出来
        self.rate = 0.0                              # 最近每次大约挪多少（丢了以后拿它推）
        self.patched = 0                             # 有几段是靠推的

    def tick(self) -> float:
        img = self.r.dev.screenshot()
        ph = TL.grid_phase(self.r.book, img)
        self.ticks += 1
        if ph is None or self.phase is None:
            self.lost += 1
            self.gap += 1
            self.phase = ph if ph is not None else self.phase
            return 0.0
        d = TL.phase_step(self.phase, ph)
        if self.gap:                                 # 中间丢了几次：这一段可能挪了不止半列，按丢之前的速度推是几整列
            guess = self.rate * (self.gap + 1)
            d += round((guess - d) / TL.COL_DX) * TL.COL_DX
            self.patched += 1
        else:
            self.biggest = max(self.biggest, abs(d))
            self.rate = d if self.ticks <= 1 else 0.5 * self.rate + 0.5 * d
        self.gap = 0
        self.total += d
        self.phase = ph
        self.img = img
        return d

    def settle(self, timeout: float = 2.5, poll: float = 0.05) -> None:
        """抬手以后等地图停稳：连续三次几乎不动。"""
        still = 0
        end = time.time() + timeout
        while time.time() < end and still < 3:
            self.r.stop.sleep(poll)
            still = still + 1 if abs(self.tick()) < 1.5 else 0


class Survey:
    def __init__(self, runner: Runner, area: int, thr: float = RT.EDGE_THR, mid: bool = False,
                 *, known_rules: bool = False):
        self.r = runner
        self.thr = thr
        self.mid = mid                               # 从区域中途开始看的（接手进行中的一局）：人物左边还有走过的列，那些列不记、对图时也不拿它们当错
        self.map = AreaMap(area=area)
        self.offset = 0.0                            # 地图比开始时往左挪了多少
        self.x0 = HOME_X                             # 开始时第 0 列（出发点 / 人物）的横坐标
        self.starts: list[int] = []                  # 第 1 列里现在能走的行
        self.views = 0
        self.skipped_home = False
        self.conservative = False
        self.expected = (COLUMNS[area - 1] if known_rules and 1 <= area <= len(COLUMNS)
                         and not mid and not runner.step_mode else None)
        dev = getattr(runner, "dev", None)
        self.endpoints = (self.expected is not None
                          and getattr(getattr(dev, "target", None), "kind", "") == "bluestacks"
                          and str(getattr(getattr(dev, "grabber", None), "name", "")).startswith("ADB"))

    def _col(self, x: float) -> int:
        return int(round((x + self.offset - self.x0) / TL.COL_DX))

    def _absorb(self, img: np.ndarray) -> tuple[int, int]:
        """把这一屏看到的记进地图。返回（最右一列的横坐标, 它的列号）。"""
        r, m = self.r, self.map
        tiles = TL.find_tiles(r.book, img)
        cols = [(x, tl) for x, tl in TL.columns(tiles) if self._col(x) >= 1]
        cols = self._fill_columns(img, cols)
        mask = RT.line_mask(img)
        info = []
        for x, tl in cols:
            c = self._col(x)
            known = [TL.Tile(x, ly, 1.0, 0.0, "", False, None) for ly in m.seen.get(c, set())]
            rows = TL.candidate_rows(tl + known)
            by_ly = {t.ly: t for t in tl}
            boss = any(t.label == "boss" for t in tl)
            for ly in rows:
                t = by_ly.get(ly)
                label = "boss" if boss else (t.kind if t is not None and t.kind else
                                             (TL.kind_at(r.book, img, x, ly) if 45 <= x <= 1235 else None))
                m.set_tile(c, ly, label, t is not None)
            info.append((x, c, rows, boss))
        for (xa, ca, ra, _), (xb, cb, rb, boss_b) in zip(info, info[1:]):
            if cb != ca + 1 or xb > 1262:
                continue
            if boss_b:                               # 首领前面只有一格商店，直接连上
                m.add_edges(ca, {(la, 416): 1.0 for la in ra})
            else:
                m.add_edges(ca, RT.column_edges(mask, xa, ra, xb, rb))
        for _x, c, _rows, boss in info:
            # 首领前面那一列（只有一格商店）这一屏没被认成格子、但上一屏看过：连线照样补上。暗的格子（商店）的边框有时认不出来——
            # 一位玩家在区域 5 最后一屏就是这样（只认出了首领），以前会停在“第 6 列和下一列之间的连线没看到”
            if boss and c >= 2 and all(ci != c - 1 for _, ci, _, _ in info) and m.seen.get(c - 1):
                m.add_edges(c - 1, {(la, 416): 1.0 for la in sorted(m.seen[c - 1])})
        self.views += 1
        if not info:
            return 0, 0
        x_r, c_r = info[-1][0], info[-1][1]
        if self.expected and c_r < self.expected and not info[-1][3]:
            m.complete = False
        elif info[-1][3] or x_r <= 870:              # 右边该有下一列的位置上什么都没有：这就是最后一列
            m.complete, m.last = True, c_r
        elif self._verified_end(c_r, x_r):
            m.complete, m.last = True, c_r
            r.log.event("survey_verified_end", area=m.area, last=c_r, x=x_r)
        r.log.event("survey_view", offset=round(self.offset), cols=[[x, c, list(rows)] for x, c, rows, _ in info], complete=m.complete)
        return x_r, c_r

    def _verified_end(self, col: int, x: int) -> bool:
        """末列还偏右时，必须同时有本版列数、预期单格和清晰的全部汇入线。"""
        m = self.map
        terminal = {1: "relic", 2: "relic", 4: "shop"}.get(m.area)
        if (not terminal or self.expected != col or x > 1200 or m.last != col
                or m.kind(col, 416) != terminal or m.shown(col, self.thr) != [416]):
            return False
        src = m.shown(col - 1, self.thr)
        return bool(len(src) == (2 if m.area == 4 else 3)
                    and all(m.kind(col - 1, ly) and m.edges.get(col - 1, {}).get((ly, 416), 0) >= .88
                            for ly in src))

    def _fill_columns(self, img: np.ndarray, cols: list[tuple[int, list[TL.Tile]]]) -> list[tuple[int, list[TL.Tile]]]:
        """这一屏里前沿一格都没认出来的列：按它该在的横坐标，用平台颜色 + 图标再找一遍（TL.column_at），找到就补进 cols。

        find_tiles 认一列靠的是格子前沿，至少要认出一格。有的列平时只有一格的前沿认得出来（比如 事件 / 印记 / 事件：上面那格被印记的图标挡着、
        下面那格被底部界面挡着，只靠中间印记格，0.59，门槛 0.5），旁边格子图标上的闪光一闪就掉到门槛下面，整列就没了。
        三位玩家的三次“第 [n] 列和下一列之间的连线没看到，地图不完整”都是这样（区域 1 的第 2 或第 4 列）：
        那一列和下一列的连线只有这一屏看得到，列没了连线就没记。——同样的事要是出在一屏的最右边，还会被当成“这就是最后一列”。

        该在哪：每一列隔 350 像素；这一屏有认出来的列，就从最近的那一列推（比累计的挪动量准），没有就按出发点和挪动量算。
        以前看过的列（self.map.seen）拿记下的行和类型去对；没看过的列要至少一格认得出图标 / 战斗标签才算数。
        """
        have = {self._col(x): x for x, _ in cols}

        def where(c: int) -> int:
            if have:
                near = min(have, key=lambda k: abs(k - c))
                return int(round(have[near] + (c - near) * TL.COL_DX))
            return int(round(self.x0 + c * TL.COL_DX - self.offset))

        out = list(cols)
        c = 1
        while where(c) <= 1210:                      # 再靠右，平台的右半边就出画面了
            x = where(c)
            if c not in have and x >= 70:
                seen = self.map.seen.get(c)
                known = {ly: self.map.rows.get(c, {}).get(ly) for ly in seen} if seen else None
                tl = TL.column_at(self.r.book, img, x, known)
                if tl:
                    out.append((x, tl))
                    self.r.log.say(f"      第 {c} 列的格子边框这一屏没认出来，按平台颜色和图标认的："
                                   f"{'、'.join(KIND_NAMES.get(t.kind, '？') for t in tl)}。", detail=True)
                    self.r.log.event("survey_fill", col=c, x=x, rows=[[t.ly, t.kind] for t in tl], known=bool(known))
            c += 1
        out.sort(key=lambda z: z[0])
        return out

    def _realign(self, img: np.ndarray, moved: float, want: float, *, endpoint: bool = False) -> float:
        """拖动中没跟住时用：拿停稳后这一屏看到的列，和已经记下的地图对，定下地图到底挪了多少。
        试“量到的 moved 再加减几整列”这几种挪法：每种挪法下，画面上每一列该是第几列就定了；以前看过的列，格子在哪几行、是什么格子要对得上。
        只有一种挪法对得上（而且至少对上了一列以前看过的）才算数，返回那种挪法；否则停。
        加了两样——一位玩家在区域 5 最后一拖停下：拖动中丢了 8 帧，量到 588（实际 700，差的不是整列）；
        停稳的画面里又只认出了首领那一列，左边的商店（上一屏看过的第 6 列）边框没认出来，于是“没有一种挪法对得上”：
        · 量到的数可能差着不是整列的一截，所以再按“看到的列必须落在整列上”反推几种挪法一起试；
        · 以前看过、按这种挪法该在画面里、这一屏却没被认成格子的列：直接去那个位置看图标（印记 / 遗物 / 事件 / 商店），
          记下的图标都对得上算对上了一列，有一个对不上就不是这种挪法。"""
        r, m = self.r, self.map
        cols = [(x, tl) for x, tl in TL.columns(TL.find_tiles(r.book, img)) if 45 <= x <= 1235 and tl]
        if endpoint and not cols:
            raise Halt("没有可用的定位列")
        cands = [] if endpoint else [moved + k * TL.COL_DX for k in (0, 1, -1, 2, -2)]
        if cols:
            base = self.x0 - cols[0][0] - self.offset            # 看到的第一列挪完以后是第 c 列 ⇒ 挪了 c·COL_DX + base
            grid = lambda mv: round((mv - base) / TL.COL_DX) * TL.COL_DX + base      # noqa: E731
            # 量到的那几种：离“整列”不到 60 像素的就贴到整列上（看到的格子比拖动中量的准；也免得同一种挪法算成两种）
            cands = [grid(mv) if abs(grid(mv) - mv) <= 60.0 else mv for mv in cands]
            c0 = int(round((want - base) / TL.COL_DX))
            for c in (c0, c0 - 1, c0 + 1, c0 - 2, c0 + 2):       # 再加上想挪的距离附近的几种整列挪法
                mv = c * TL.COL_DX + base
                if all(abs(mv - o) > 1.0 for o in cands):
                    cands.append(mv)
        cands = [mv for i, mv in enumerate(cands) if all(abs(mv - o) > 1.0 for o in cands[:i])]
        good: list[tuple[int, float]] = []
        for mv in cands:
            if abs(mv - want) > 1.6 * TL.COL_DX or mv * want < -60.0 * abs(want):
                continue
            off = self.offset + mv
            hits, bad = 0, False
            for x, tl in cols:
                pos = (x + off - self.x0) / TL.COL_DX
                c = int(round(pos))
                if self.mid and c < 1 and abs(pos - c) * TL.COL_DX <= 45:
                    continue                         # 走过的列（人物所在的那一列和它左边的）：地图里没记，不比
                if abs(pos - c) * TL.COL_DX > 45 or c < 1:
                    bad = True
                    break
                seen = m.seen.get(c)
                if not seen:
                    continue
                # 以前看过这一列：这次看到的格子得落在那一列的行上（被界面挡住漏看一两格不算错），两次都认出类型的格子类型要一样
                may = set(TL.candidate_rows([TL.Tile(x, ly, 1.0, 0.0, "", False, None) for ly in seen]))
                was = m.rows.get(c, {})
                same = 0
                for t in tl:
                    now_kind = "boss" if t.label == "boss" else t.kind
                    if t.ly not in may or (was.get(t.ly) and now_kind and was[t.ly] != now_kind):
                        bad = True
                        break
                    same += 1 if (was.get(t.ly) and now_kind) or t.ly in seen else 0
                if bad:
                    break
                hits += 1 if same else 0
            shown = {int(round((x + off - self.x0) / TL.COL_DX)) for x, _ in cols}
            for c, rows_seen in (() if bad else sorted(m.seen.items())):
                x = c * TL.COL_DX + self.x0 - off
                if c < 1 or c in shown or not 45 <= x <= 1235:
                    continue
                was = {ly: k for ly, k in m.rows.get(c, {}).items() if ly in rows_seen and k in TL.ICON_KINDS}
                if not was:
                    continue
                now = {ly: TL.kind_at(r.book, img, int(round(x)), ly) for ly in was}
                if any(now[ly] and now[ly] != was[ly] for ly in was):
                    bad = True
                    break
                hits += 1 if all(now[ly] == was[ly] for ly in was) else 0
            if not bad and hits:
                good.append((hits, mv))
        best = max((h for h, _ in good), default=0)
        top = [mv for h, mv in good if h == best]
        if not endpoint:
            r.log.event("survey_realign", moved=round(moved), want=round(want), fits=[[h, round(mv)] for h, mv in good])
        if len(top) != 1 or (endpoint and len(good) != 1):
            raise Halt("拖动地图时没跟住，停稳以后拿看到的格子和记下的地图也对不出挪了多少"
                       + ("（没有一种挪法对得上）" if not top else "（有两种挪法都对得上）") + "，不敢按这次看到的排路线")
        if not endpoint and abs(top[0] - moved) > 1.0:
            r.log.say(f"      拖动中没跟住，量到的是 {moved:.0f} 像素；和记下的地图一对，实际挪了 {top[0]:.0f} 像素。")
        return top[0]

    def _endpoint(self, dist: float) -> tuple[Seen, float] | None:
        """慢速 ADB 不在移动手指时取图。抬手后用两个独立的、唯一对齐的画面核实位移。"""
        r = self.r
        previous = None
        end = time.monotonic() + 2.5
        for tick in range(1, 8):
            r.stop.check()
            now = r.look()
            if now.page != "map":
                return None
            try:
                moved = self._realign(now.img, dist, dist, endpoint=True)
                # 列图案相似时可能错对整列。只在碰到右边界时容许短拖，回程另有发光列兜底。
                if dist > 0 and self.expected and abs(moved - dist) > 80:
                    last_x = self.x0 + self.expected * TL.COL_DX - self.offset - moved
                    if moved > dist or last_x > 870:
                        raise _UncertainDrag("定位偏离拖距，且未到地图右边界")
                # 整列相位可能在根本没拖动时也一致。前进时原来的发光列不应留在原位。
                if dist > 0:
                    glow = TL.reachable(TL.find_tiles(r.book, now.img))
                    if glow and abs(glow[0].x - self.home_x) <= 45:
                        raise _UncertainDrag("发光列还在起点")
            except _UncertainDrag:
                raise
            except Halt:
                moved = None
            if moved is not None and previous is not None and abs(previous - moved) < 1.5:
                r.log.event("survey_drag", want=round(dist), got=round(moved), ticks=tick,
                            biggest=0, lost=0, method="endpoints")
                return now, moved
            previous = moved
            if time.monotonic() >= end:
                break
            # 不用 pause 提前抓图，以免第二帧实际来自等待之前。
            r.stop.sleep(max(.03, .16 - now.ms / 1000))
        raise _UncertainDrag("停稳后两次对图未能确认同一位移")

    def _start_x(self, dist: float) -> float:
        """在能拖足距离的区间内优先从两列之间起拖，避开格子本身。"""
        rng = self.r.human.rng
        lo, hi = ((max(dist + 90.0, 760.0), 1190.0) if dist > 0
                  else (90.0, min(1190.0 + dist, 520.0)))
        if not self.expected:
            return rng.uniform(lo, hi)
        origin = self.x0 - self.offset
        gap = TL.COL_DX
        centers = [origin + (i + .5) * gap for i in range(-1, self.expected + 2)]
        x = min(centers, key=lambda mid: (max(lo - mid, mid - hi, 0), -mid if dist > 0 else mid))
        if lo - 36 <= x <= hi + 36:
            return rng.uniform(max(lo, x - 36), min(hi, x + 36))
        return rng.uniform(lo, hi)

    def _drag(self, seen: Seen, dist: float, label: str) -> tuple[Seen, float] | None:
        """把地图拖 dist 像素（正数 = 往左拖，看右边）。返回（停稳后的画面, 实际挪了多少）。"""
        r = self.r
        rng = r.human.rng
        d = abs(dist)
        sx = self._start_x(dist)
        sy = rng.uniform(325.0, 375.0) if self.conservative else rng.uniform(325.0, 480.0)
        ex, ey = sx - dist, sy + rng.uniform(-28.0, 28.0)
        tr = None if self.endpoints else Tracker(r, seen.img)
        speed = rng.uniform(880.0, 1050.0) if self.endpoints else rng.uniform(640.0, 820.0)
        res = r.swipe(seen, (sx, sy), (ex, ey), label, duration=max(0.55, d / speed),
                      on_tick=tr.tick if tr else None, hold_end=rng.uniform(0.22 if self.endpoints else 0.16, 0.3))
        if res == "changed":
            return None
        if res == "manual":
            r.log.say("      你来拖的话我量不出挪了多少，这次看图作废。")
            raise Halt("看全图的时候改成了手动拖动，没法继续量")
        if tr is None:
            return self._endpoint(dist)
        tr.settle()
        now = r.look()
        if now.page != "map":
            return None
        moved = tr.total
        bad = tr.lost > max(2, tr.ticks // 3) or tr.biggest > 150.0                 # 以前到这个程度就直接停了
        # 量到的和想挪的差了半列以上：可能两帧之间整列整列地跳了（相位只认得出不到半列的挪动）。
        # 2026-12-04 真机：区域 2 想挪 690、量到 −10，实际挪了约 700，于是当成「拖不动、到头了」，只记了 2 列，人物也拖没了。
        off = abs(moved - dist) > 0.5 * TL.COL_DX
        if bad or tr.patched or off:                                              # 没跟住：停稳以后和记下的地图对一遍再定
            r.log.event("survey_track_bad", lost=tr.lost, ticks=tr.ticks, biggest=round(tr.biggest), patched=tr.patched, got=round(tr.total),
                        off=off)
            end = TL.grid_phase(r.book, now.img)
            if end is not None and tr.phase is not None:                          # 停稳的画面量得准：把零头对齐到它上面
                moved += TL.phase_step(tr.phase, end)
            try:
                moved = self._realign(now.img, moved, dist)
            except Halt:
                if bad and not (dist > 0 and self.expected and self.map.last < self.expected and abs(moved) < 40):
                    raise
                # 只丢了一两次（以前这种情况是直接信量到的数）：对不出来就还是信它
        r.log.event("survey_drag", want=round(dist), got=round(moved), ticks=tr.ticks, biggest=round(tr.biggest), lost=tr.lost)
        r.log.say(f"      地图挪了 {moved:.0f} 像素（想挪 {dist:.0f}）", detail=True)
        return now, moved

    def _delayed_drag(self, want: float, cur: Seen) -> tuple[Seen, float] | None:
        """窗口拖动期间可能始终是旧画面。只在两次独立的 ADB 读图唯一对齐时接续这次拖动。"""
        r = self.r
        previous = None
        for _ in range(2):
            r.stop.check()
            alt = r.look_alt()
            if alt.page != "map" or alt.res.busy or TL.area_number(r.book, alt.img) != self.map.area:
                return None
            if abs(self.offset) < 40:
                glow = TL.reachable(TL.find_tiles(r.book, alt.img))
                if glow and abs(glow[0].x - self.home_x) <= 45:
                    if sorted(t.ly for t in glow) != self.starts:
                        return None
                    return alt, 0.
            try:
                real = self._realign(alt.img, want, want, endpoint=True)
            except Halt:
                r.verify_window(cur.img)
                return alt, 0.
            if real < 40 or abs(real - want) > 80 or (previous is not None and abs(real - previous) >= 1.5):
                r.verify_window(cur.img)
                return alt, 0.
            previous = real
        # 若窗口仍在原位，先交给现有窗口校验切换通道，避免下次再用旧帧。
        current = r.look()
        if current.page != "map" or current.res.busy:
            return None
        try:
            measured = self._realign(current.img, want, want, endpoint=True)
        except Halt:
            measured = None
        if measured is None or abs(measured - real) > 4:
            if r.verify_window(current.img):
                self.endpoints = not self.conservative
        r.log.event("survey_delayed", area=self.map.area, want=round(want), got=round(real))
        r.log.say(f"      窗口未及时显示位移，ADB 两帧核实已拖动 {real:.0f} 像素，继续读图。")
        return alt, real

    def _home_by_glow(self) -> Seen | None:
        """拖回原位的备用办法（2026-12-02 真机：区域 4 拖回来时地图只挪了一半，量不准也对不上，停了）：
        不靠量挪了多少，看发光（能走）的那一列——它在原位时在 home_x。在画面里就按它和 home_x 差多少慢慢拖过去；
        不在画面里（还在左边）就往右拖一列。对上了把挪动量记成 0。"""
        r = self.r
        rng = r.human.rng
        for _ in range(HOME_TRIES):
            now = r.look()
            if now.page != "map":
                return None
            rc = TL.reachable(TL.find_tiles(r.book, now.img))
            if rc and abs(rc[0].x - self.home_x) <= 45.0:
                self.offset = 0.0
                r.log.say("      发光的格子回到原位了。")
                r.log.event("survey_home_glow", x=round(rc[0].x), home=round(self.home_x))
                return now
            dist = (rc[0].x - self.home_x) if rc else -TL.COL_DX     # 正数 = 往左拖
            d = min(abs(dist), 700.0)
            dist = d if dist > 0 else -d
            sx = rng.uniform(max(d + 90.0, 760.0), 1190.0) if dist > 0 else rng.uniform(90.0, min(1190.0 - d, 520.0))
            sy = rng.uniform(325.0, 480.0)
            res = r.swipe(now, (sx, sy), (sx - dist, sy + rng.uniform(-20.0, 20.0)), "慢慢把地图拖回人物所在的位置",
                          duration=max(1.0, d / 400.0), hold_end=0.4)
            if res == "changed":
                return None
            if res == "manual":
                raise Halt("拖回原位的时候改成了手动拖动")
            r.pause(0.8)
        raise Halt("看发光的格子也没能把地图拖回原位")

    def run(self, seen: Seen, *, decide: Callable[[AreaMap, list[int]], bool] | None = None) -> AreaMap | None:
        """图读全后先决定是否重开，继续走才回原位。画面中途变了返回 None。"""
        try:
            return self._scan(seen, decide)
        except _UncertainDrag as exc:
            self.r.log.say(f"      {exc}，回到发光列后重新逐帧看图。")
            self.r.log.event("survey_fallback", area=self.map.area, reason=str(exc))
            self.r.stop.sleep(.45)
            home = self._home_by_glow()
            if home is None:
                return None
            self.map = AreaMap(area=self.map.area)
            self.views = 0
            self.endpoints = False
            self.conservative = True
            return self._scan(home, decide)

    def _scan(self, seen: Seen, decide: Callable[[AreaMap, list[int]], bool] | None) -> AreaMap | None:
        r = self.r
        rc = TL.reachable(TL.find_tiles(r.book, seen.img))
        if not rc:
            return None
        self.x0 = rc[0].x - TL.COL_DX
        self.home_x = float(rc[0].x)                 # 原位时发光（能走）的那一列在哪：拖回来时拿它核对回没回到原位
        self.starts = sorted(t.ly for t in rc)
        r.log.say("      先看全图，记下格子和连线。" + ("用停稳后的两帧核对位置。" if self.endpoints else ""))
        x_r, _ = self._absorb(seen.img)
        cur = seen
        drags = 0
        while not self.map.complete and drags < MAX_DRAGS:
            if self.expected and self.map.area == 1 and not self.conservative and not drags:
                # 开局三人加入后发光列先出现，地图有时仍不接受拖动。等入场动画收尾。
                r.stop.sleep(.45)
            # 一、四、五区首拖多看一列。若最右列被遮挡，按最后一个实见列继续看，不补造连线。
            wide = (self.expected and not self.conservative and self.map.area in (1, 4, 5)
                    and not drags and self.map.last == 2)
            left = 138.0 if wide else 300.0
            want = float(np.clip(x_r - left, 300.0, 880.0))
            got = self._drag(cur, want, "向左拖动地图，看后面几列")
            drags += 1
            if got is None:
                return None
            cur, moved = got
            if (moved < 40 and self.expected and self.map.last < self.expected
                    and getattr(r.dev.grabber, "name", "") == "蓝叠窗口截图"):
                confirmed = self._delayed_drag(want, cur)
                if confirmed is None:
                    return None
                cur, moved = confirmed
            if moved < 40 and self.expected and self.map.last < self.expected:
                # 还没看到末列就空拖不代表到头。重扫前用设备画面排除窗口旧帧。
                why = f"地图只看到 {self.map.last}/{self.expected} 列，拖动仅移动 {moved:.0f} 像素"
                r.log.event("survey_stall", area=self.map.area, last=self.map.last,
                            expected=self.expected, moved=round(moved), retry=not self.conservative)
                if self.conservative:
                    raise Halt(why + "，已重扫一次，暂停选路")
                raise _UncertainDrag(why)
            self.offset += moved
            if moved < 40.0:                         # 拖不动了：已经到头
                self.map.complete = True
                break
            x_r, _ = self._absorb(cur.img)
        if not self.map.complete:
            raise Halt(f"拖了 {drags} 次还没看到这个区域的尽头")
        missing = [c for c in range(1, self.map.last) if not self.map.edges.get(c)]
        if self.endpoints and (missing or (self.expected and self.map.last != self.expected)):
            raise _UncertainDrag("快扫列数或连线不完整")
        if self.expected and self.map.last != self.expected:
            raise Halt(f"地图读到 {self.map.last} 列，与本版国服应有的 {self.expected} 列不符，暂停选路")
        self.skipped_home = bool(not missing and decide and decide(self.map, self.starts))
        if self.skipped_home:
            r.log.event("survey_skip_home", area=self.map.area, offset=round(self.offset))
            r.log.say("      这张图已决定重开，在当前位置复核撤退按钮，省去回拖。")
        else:
            result = self._return_home(cur)
            if result is None:
                return None
            cur, back = result
            drags += back
        r.log.event("survey_done", area=self.map.area, last=self.map.last, views=self.views, drags=drags,
                    missing=missing, starts=self.starts, skipped_home=self.skipped_home,
                    rows={str(c): {str(ly): lab for ly, lab in rr.items()} for c, rr in self.map.rows.items()},
                    edges={str(c): {f"{la}>{lb}": s for (la, lb), s in e.items()} for c, e in self.map.edges.items()})
        if missing:
            raise Halt(f"第 {missing} 列和下一列之间的连线没看到，地图不完整")
        crossed = self.map.crossed(self.thr)
        if crossed:
            r.log.say("      " + "；".join(f"第 {c} 列 {RO.row_name(la)}→{RO.row_name(lb)} 的连线（得分 {sc:.2f}）和一条更清楚的连线交叉了，"
                                         "游戏里连线不交叉，按没有这条算" for c, la, lb, sc in crossed) + "。")
            r.log.event("survey_crossed", area=self.map.area, lines=[[c, la, lb, sc] for c, la, lb, sc in crossed])
        self.final = cur
        return self.map

    def _return_home(self, cur: Seen) -> tuple[Seen, int] | None:
        r = self.r
        back = 0
        while abs(self.offset) > 45.0 and back < MAX_DRAGS:
            # 返程不再读新列。长图均分两次，最后仍以能走的发光列为准。
            longer = self.endpoints or (self.expected and not self.conservative)
            if longer and 1060 < self.offset <= 2120:
                want = -self.offset / 2
            else:
                step = 1060.0 if longer else BACK_STEP
                want = -float(np.clip(self.offset, -step, step))
            try:
                got = self._drag(cur, want, "把地图拖回人物所在的位置")
            except Halt as e:                        # 拖回来的路上没跟住、又对不上：不用量的了，看发光的格子回没回到原位
                r.log.say(f"      拖回原位时没跟住（{e}）：改成看发光的格子，一点一点拖回原位。")
                home = self._home_by_glow()
                if home is None:
                    return None
                cur = home
                break
            back += 1
            if got is None:
                return None
            cur, moved = got
            self.offset += moved
            if abs(moved) < 25.0 and abs(self.offset) > 45.0:
                r.log.event("survey_return_stall", area=self.map.area, offset=round(self.offset))
                home = self._home_by_glow()
                if home is None:
                    return None
                cur = home
                break
        if abs(self.offset) > 45.0:
            raise Halt(f"地图没拖回原位（还差 {self.offset:.0f} 像素）")
        rc_end = TL.reachable(TL.find_tiles(r.book, cur.img))
        if not rc_end or abs(rc_end[0].x - self.home_x) > 45.0:      # 量的说回到原位了，画面上发光的格子却不在原位：照发光的格子拖回来
            r.log.say("      量的说地图回到原位了，画面上发光的格子却不在原位：改成看发光的格子，一点一点拖回原位。")
            r.log.event("survey_home_check", seen=[round(x.x) for x in rc_end], home=round(self.home_x))
            home = self._home_by_glow()
            if home is None:
                return None
            cur = home
        return cur, back
