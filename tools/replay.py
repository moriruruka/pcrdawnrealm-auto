"""离线回放台：把跑过的每一局日志当成局面库，任何决策策略先在离线重放打分（不花门票、不用模拟器）。

做三件事：
  scan    每一局有多少区域地图、商店、判断、战斗、最后多少分。
  route   每一张区域地图，用「旧价值表」和「商店接 DP」两套格子价值各挑一次路线，看差在哪、差多少分；
          顺带自检：旧价值表挑出来的路线必须和当时记录里的那条一模一样，否则这个回放台不可信。
  calib   商店模型的常数（一个区域挣多少金币、路上有店的把握）和实测对不对：地图净收入 = 花掉的 + 剩的 - 开局本金。

用法（在项目根）：
  python tools\replay.py scan
  python tools\replay.py route [--lap 目录名]
  python tools\replay.py calib
  python tools\replay.py all
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import os
SRC = Path(os.environ.get("PCR_SRC") or (ROOT / "src"))  # 被改造的那个开源项目
DEFAULT_LAPS = SRC / "logs" / "laps"


def boot() -> None:
    """把被改造项目的 src 放进 sys.path（回放要直接用它自己的路线/商店/分数代码）。"""
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))


boot()
from longniang_pcr.maze import route as R          # noqa: E402
from longniang_pcr.maze import shopplan as SP      # noqa: E402
from longniang_pcr.ops.vision.routes import EDGE_THR   # noqa: E402


# ---------------------------------------------------------------- 读日志
@dataclass
class Lap:
    dir: Path
    events: list[dict]

    @property
    def name(self) -> str:
        return self.dir.name

    def kind(self, *kinds: str) -> list[dict]:
        want = set(kinds)
        return [e for e in self.events if e.get("kind") in want]

    def hud_before(self, t: float) -> dict | None:
        """t 之前最近的一次 hud（手里的金币/角色数/遗物数都在里面）。"""
        out = None
        for e in self.events:
            if e.get("t", 0) > t:
                break
            if e.get("kind") == "hud":
                out = e
        return out


def load_lap(d: Path) -> Lap | None:
    f = d / "events.jsonl"
    if not f.is_file():
        return None
    evs = []
    with f.open(encoding="utf-8", errors="replace") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                evs.append(json.loads(line))
            except ValueError:
                continue
    return Lap(d, evs) if evs else None


def laps(base: Path) -> list[Lap]:
    out = []
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if d.is_dir():
            lap = load_lap(d)
            if lap is not None:
                out.append(lap)
    return out


# ---------------------------------------------------------------- 地图 / 价值表
def area_map(ev: dict) -> R.AreaMap:
    """survey_done 事件 → AreaMap（日志里行高和连线都是字符串键）。"""
    m = R.AreaMap(area=int(ev.get("area") or 0), last=int(ev.get("last") or 0), complete=True)
    for col, rows in (ev.get("rows") or {}).items():
        c = int(col)
        for ly, lab in rows.items():
            m.set_tile(c, int(ly), lab, seen=lab is not None)
    for col, es in (ev.get("edges") or {}).items():
        c = int(col)
        d = {}
        for k, s in es.items():
            a, b = k.split(">")
            d[(int(a), int(b))] = float(s)
        m.add_edges(c, d)
    m.last = max(m.last, int(ev.get("last") or 0))
    return m


def dp_shop_value(coins: int | None, area: int, f: float = 1.0) -> float:
    """路过这家店值多少分：按商店自己的 DP 现算 —— 「逛这一家的期望」减「不逛、把钱带走的期望」。
    旧公式是 金币/4.4 再按区域打折，等于假设金币一定花得掉、而且花得一样划算。"""
    if coins is None:
        return R.shop_value(None, area)
    pl = SP.Planner(int(coins), f, area=area, trap=(area == SP.TRAP_AREA))
    i = min(max(0, int(coins) // SP.STEP), pl.n - 1)
    return float(pl.fresh_value()[i] - pl.F[i])


def values_with(coins: int | None, area: int, shop: float | str = "auto") -> dict[str, float]:
    v = R.tile_values(None, coins, area)
    if shop != "auto":
        v["shop"] = float(shop)
    return v


# ---------------------------------------------------------------- scan
def cmd_scan(base: Path, only: str | None) -> None:
    print(f"{'局':34s} {'秒':>7s} {'区':>3s} {'地图':>4s} {'商店':>4s} {'判断':>4s} {'战斗':>4s} {'分数':>7s}")
    for lap in laps(base):
        if only and only not in lap.name:
            continue
        t = lap.events[-1].get("t", 0.0)
        fs = next((e for e in lap.events if e.get("kind") == "final_score"), None)
        print(f"{lap.name:34s} {t:7.0f} "
              f"{len(lap.kind('survey_done')):3d} {len(lap.kind('plan')):4d} {len(lap.kind('shop')):4d} "
              f"{len(lap.kind('choice')):4d} {len(lap.kind('battle_end')):4d} "
              f"{str((fs or {}).get('score') or '-'):>7}")


# ---------------------------------------------------------------- route
KIND_CN = R.KIND_NAMES


def cmd_route(base: Path, only: str | None) -> None:
    tot_old = tot_new = 0.0
    changed = 0
    same = differ = 0
    print("每张地图：旧表 vs 商店接 DP（Δ>0 = 新表认为这条路更值分）")
    for lap in laps(base):
        if only and only not in lap.name:
            continue
        for ev in lap.kind("survey_done"):
            area = int(ev.get("area") or 0)
            starts = [int(x) for x in (ev.get("starts") or [])]
            if not starts:
                continue
            m = area_map(ev)
            hud = lap.hud_before(ev.get("t", 0.0)) or {}
            coins = hud.get("coins")
            old_v = values_with(coins, area, "auto")
            new_v = dict(old_v)
            new_v["shop"] = dp_shop_value(coins, area)
            a = R.best_route(m, 1, starts, EDGE_THR, old_v, R.Need())
            b = R.best_route(m, 1, starts, EDGE_THR, new_v, R.Need())
            rec = next((e for e in lap.kind("plan")
                        if e.get("area") == area and e.get("t", 0) >= ev.get("t", 0)), None)
            rec_path = [tuple(p) for p in (rec or {}).get("path") or []]
            ok_same = (rec_path == a.path) if rec_path else None
            if ok_same is True:
                same += 1
            elif ok_same is False:
                differ += 1
            tot_old += a.value
            tot_new += b.value
            changed += int(a.path != b.path)
            mark = "同" if a.path == b.path else "换"
            print(f"\n[{lap.name[:18]}] 区域 {area}  金币 {coins}  起点 {starts}  {mark}"
                  f"  旧 {a.value:.0f} → 新 {b.value:.0f}（Δ{b.value - a.value:+.0f}）"
                  f"  自检 {'记录一致' if ok_same else ('记录不一致' if ok_same is False else '无记录')}")
            print(f"   旧路 {a.text()}")
            if a.path != b.path:
                print(f"   新路 {b.text()}")
                diff = [f"第{c}列 {KIND_CN.get(ka, '？')}→{KIND_CN.get(kb, '？')}"
                        for (c, _), ka, kb in zip(a.path, a.kinds, b.kinds) if ka != kb]
                if diff:
                    print("   变动 " + "、".join(diff))
                else:
                    print("   变动 " + "、".join(f"第{c}列 上/下行不同" for (c, _la), (_c2, _lb) in zip(a.path, b.path) if _la != _lb))
    print(f"\n合计：旧 {tot_old:.0f} 分 / 新 {tot_new:.0f} 分（改选 {changed} 张，估值口径不同，差值不代表实际增分）；"
          f"自检 {same} 张一致、{differ} 张不一致")
    if differ:
        print("！自检有出入：这个回放台还不够可信，先别拿它验收新策略。")


# ---------------------------------------------------------------- calib
def coin_flow(lap: Lap) -> tuple[int, int, int, int] | None:
    """只校准有起点和终点的完整局。shop_buy.n 是本店累计序号，每条日志只买了一件。"""
    try:
        fs = lap.kind("final_score")[0]
        first = lap.kind("hud")[0]
        if (fs.get("score") is None or first.get("moves") != 0 or lap.kind("shop_buy_lost")
                or {e["area"] for e in lap.kind("survey_done")} != set(range(1, 6))):
            return None
        bills = [int(e["item"][4]) for e in lap.kind("shop_buy")]
        updates = [int(e["cost"]) for e in lap.kind("shop_refresh")]
        initial, left = int(first["coins"]), int(fs["coins"])
        if min([initial, left, *bills, *updates]) < 0:
            return None
        return initial, sum(bills), sum(updates), left
    except (KeyError, IndexError, ValueError, TypeError, OverflowError):
        return None


def cmd_calib(base: Path, only: str | None) -> None:
    print("按完整局校准金币净收入，扣除开局本金，不以未结束的局面代替整局")
    amounts, skipped = [], 0
    for lap in laps(base):
        if only and only not in lap.name:
            continue
        flow = coin_flow(lap)
        if flow is None:
            skipped += 1
            continue
        initial, spent, refresh, left = flow
        income = spent + refresh + left - initial
        amounts.append(income)
        print(f"  {lap.name:34s} 净收入 {income:6,d}（买 {spent:,} + 刷新 {refresh:,} + 剩 {left:,} − 本金 {initial:,}）"
              f"  / 5 个区域 = {income / 5:6.0f}/区")
    print(f"  有效 {len(amounts)} 局，跳过 {skipped} 局" +
          (f"，每区平均 {sum(amounts) / len(amounts) / 5:,.0f} 金币" if amounts else ""))
    print(f"  当前模型：INCOME_PER_AREA={SP.INCOME_PER_AREA}（5 区 {SP.INCOME_PER_AREA * 5:,}）、SHOP_P={SP.SHOP_P}")


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="离线回放台：拿跑过的日志验收任何决策策略")
    ap.add_argument("cmd", nargs="?", default="all", choices=("scan", "route", "calib", "all"))
    ap.add_argument("--laps", default=str(DEFAULT_LAPS))
    ap.add_argument("--lap", default=None, help="只看这一局（目录名的一部分）")
    a = ap.parse_args(argv)
    base = Path(a.laps)
    if not base.is_dir():
        print(f"找不到日志目录：{base}")
        return 2
    if a.cmd in ("scan", "all"):
        cmd_scan(base, a.lap)
        print()
    if a.cmd in ("route", "all"):
        cmd_route(base, a.lap)
        print()
    if a.cmd in ("calib", "all"):
        cmd_calib(base, a.lap)
    return 0


if __name__ == "__main__":
    sys.exit(main())
