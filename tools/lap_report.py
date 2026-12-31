# -*- coding: utf-8 -*-
"""整局（lap）报告：把 src/logs/laps/<lap>/events.jsonl 变成人能看的一页纸。

用法：
    python tools/lap_report.py                 # 看最新一局
    python tools/lap_report.py <lap 目录>
    python tools/lap_report.py --all           # 每局一行总览

产出：终端摘要 + <lap>/report.md
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import statistics
import sys
from pathlib import Path

LAPS_DEFAULT = Path(__file__).resolve().parents[1] / "src" / "logs" / "laps"
CPU_DEFAULT = Path(__file__).resolve().parent.parent / "_probe" / "cpu_lap1.csv"   # 默认取最新的 cpu_lap*.csv（见 pick_cpu）

# 空隙分类：这些成对事件之间的时间是「等游戏」还是「等我自己」
PAIR_LABEL = {
    ("tap", "see"): "点完 → 看到下一幕（游戏切换 + 我轮询 + 稳定判定）",
    ("see", "tap"): "看到画面 → 真的点下去（反应时间 + 判断 + 点之前的复核）",
    ("late_up", "see"): "抬手晚了 → 才看下一眼",
    ("battle_view", "battle_end"): "战斗进行中",
    # gate_mode 成对间隔 = 两次切档之间隔了多久，切档本身只是两个 syscall（<1 ms），不是开销，别算进空隙
    ("survey_drag", "survey_drag"): "看全图（拖地图）",
    ("survey_view", "survey_drag"): "看全图（等画面稳定）",
}


def load_events(lap: Path) -> list[dict]:
    p = lap / "events.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def pct(x: float, total: float) -> str:
    return f"{100.0 * x / total:.1f}%" if total else "-"


def latest_cpu() -> Path | None:
    """不给 --cpu 就用最新那份 _probe/cpu_lap*.csv（以前硬编码 cpu_lap1.csv，报告里贴的是上一局的 CPU）。"""
    here = Path(__file__).resolve().parent.parent / "_probe"
    found = sorted(here.glob("cpu_lap*.csv"), key=lambda f: f.stat().st_mtime)
    return found[-1] if found else None


def cpu_stats(path: Path) -> dict:
    if not path or not path.exists():
        return {}
    try:
        data = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    except Exception:
        return {}
    out = {}
    for key in ("sim_cores", "emu_cores", "python_cores", "cache_rows"):
        vals = []
        for r in data:
            v = r.get(key)
            if v in (None, ""):
                continue
            try:
                vals.append(float(v))
            except ValueError:
                pass
        if vals:
            vals.sort()
            out[key] = dict(mean=sum(vals) / len(vals), p50=vals[len(vals) // 2],
                            p90=vals[int(len(vals) * 0.9)], mx=vals[-1],
                            busy=sum(1 for v in vals if v > 0.8) / len(vals), n=len(vals))
    return out


def report(lap: Path, cpu: Path | None = None) -> str:
    rows = load_events(lap)
    if not rows:
        return f"# {lap.name}\n（events.jsonl 是空的）\n"
    total = float(rows[-1]["t"])
    O: list[str] = []
    P = O.append
    kind = collections.Counter(r["kind"] for r in rows)
    taps = kind["tap"]
    P(f"# 整局报告 · {lap.name}")
    P("")
    P(f"- 总墙钟 **{total:.1f} s（{total / 60:.1f} 分）**，事件 {len(rows)} 条")
    P(f"- 交互：tap {taps}、swipe {kind['swipe']}、see {kind['see']}")
    if taps:
        P(f"- 平均每一下点击摊 **{total / taps:.2f} s** 墙钟")

    # ---------- 时间去哪了：成对事件 ----------
    agg = collections.defaultdict(lambda: [0, 0.0])
    for a, b in zip(rows, rows[1:]):
        k = (a["kind"], b["kind"])
        dt = float(b["t"]) - float(a["t"])
        if dt <= 0:
            continue
        if "gate_mode" in k or "gate" in k:      # 切档只是两个 syscall，成对间隔是「两次切档之间隔了多久」，不是开销
            continue
        e = agg[k]
        e[0] += 1
        e[1] += dt
    P("")
    P("## 时间去哪了（相邻事件成对汇总，只列总时长前 12）")
    P("")
    P("| 段 | 次数 | 合计秒 | 占整局 | 单次均值 |")
    P("|---|---|---|---|---|")
    for (ka, kb), (n, s) in sorted(agg.items(), key=lambda kv: -kv[1][1])[:12]:
        label = PAIR_LABEL.get((ka, kb), f"{ka} → {kb}")
        P(f"| {label} | {n} | {s:.1f} | {pct(s, total)} | {s / n:.2f}s |")

    # ---------- 判断开销 ----------
    judges: list[tuple[str, float, int, str]] = []
    for r in rows:
        if r["kind"] == "team_plan":
            judges.append(("编队/出战", float(r.get("seconds") or 0), int(r.get("sims") or 0),
                           "超预算" if r.get("over") else ""))
        elif r["kind"] == "choice":
            judges.append((r.get("种类") or "选择", float(r.get("耗时") or 0), int(r.get("模拟") or 0), ""))
        elif r["kind"] in ("full_done", "full_cancelled"):
            judges.append(("后台整关预计算", float(r.get("seconds") or 0), int(r.get("sims") or 0),
                           "被取消" if r["kind"] == "full_cancelled" else ""))
        elif r["kind"] in ("pre_mark_used", "pre_mark_done"):
            judges.append(("印记预计算", float(r.get("seconds") or 0), int(r.get("sims") or 0), ""))
    js = sum(j[1] for j in judges)
    jm = sum(j[2] for j in judges)
    P("")
    P(f"## 判断合计：{len(judges)} 次、{jm} 场模拟、**{js:.1f} s（占整局 {pct(js, total)}）**")
    if judges:
        byname = collections.defaultdict(lambda: [0, 0, 0.0, 0.0])
        for name, secs, sims, flag in judges:
            b = byname[name]
            b[0] += 1
            b[1] += sims
            b[2] += secs
            b[3] = max(b[3], secs)
        P("")
        P("| 类别 | 次数 | 模拟场次 | 合计秒 | 最慢 |")
        P("|---|---|---|---|---|")
        for name, b in sorted(byname.items(), key=lambda kv: -kv[1][2]):
            P(f"| {name} | {b[0]} | {b[1]} | {b[2]:.2f} | {b[3]:.2f} |")
        bad = [(n, s, m, f) for n, s, m, f in judges if f]
        if bad:
            P("")
            P("超预算 / 被取消：")
            for n, s, m, f in bad[:10]:
                P(f"- {n}：{s:.2f}s / {m} 场（{f}）")

    # ---------- 战斗 ----------
    be = [r for r in rows if r["kind"] == "battle_end"]
    if be:
        real = sum(float(r.get("seconds") or 0) for r in be)
        game = sum(float(r.get("game") or 0) for r in be)
        P("")
        P(f"## 战斗 {len(be)} 场：现实合计 {real:.1f}s（{pct(real, total)}），游戏内合计 {game:.1f}s")
        P("")
        P("| # | 现实 | 游戏内 | 比值 | 结果 |")
        P("|---|---|---|---|---|")
        for i, r in enumerate(be, 1):
            g = float(r.get("game") or 0)
            P(f"| {i} | {float(r.get('seconds') or 0):.1f}s | {g:.0f}s | "
              f"{(float(r.get('seconds') or 0) / g if g else 0):.2f} | {r.get('result')} |")

    # ---------- 步进节奏 ----------
    steps = [float(r["t"]) for r in rows if r["kind"] == "tap"]
    if len(steps) > 3:
        gaps = [b - a for a, b in zip(steps, steps[1:]) if b > a]
        gaps.sort()
        P("")
        P(f"## 步进节奏：相邻两次点击之间 中位 **{statistics.median(gaps):.2f}s**、"
          f"p75 {gaps[int(len(gaps) * 0.75)]:.2f}s、p90 {gaps[int(len(gaps) * 0.9)]:.2f}s")

    # ---------- CPU ----------
    cs = cpu_stats(cpu)
    if cs:
        P("")
        P(f"## CPU（{cs.get('sim_cores', {}).get('n', 0)} 秒采样）")
        P("")
        for key, label in (("sim_cores", "模拟程序"), ("emu_cores", "蓝叠"), ("python_cores", "本进程")):
            s = cs.get(key)
            if s:
                P(f"- {label}：均 {s['mean']:.2f} 核 / p50 {s['p50']:.2f} / p90 {s['p90']:.2f} / 峰 {s['mx']:.2f}"
                  f"（>0.8 核占 {100 * s['busy']:.0f}%）")
        s = cs.get("cache_rows")
        if s:
            P(f"- 缓存新增：均 {s['mean']:.1f} 行/秒")

    # ---------- 结论 ----------
    P("")
    P("## 一眼结论")
    tap_see = agg.get(("tap", "see"), [0, 0.0])
    see_tap = agg.get(("see", "tap"), [0, 0.0])
    P(f"- 「等画面切换」{tap_see[1]:.0f}s（{pct(tap_see[1], total)}）+「我自己慢」{see_tap[1]:.0f}s"
      f"（{pct(see_tap[1], total)}）= 节奏开销 {pct(tap_see[1] + see_tap[1], total)}")
    P(f"- 判断/模拟 {js:.0f}s = {pct(js, total)}；战斗 {sum(float(r.get('seconds') or 0) for r in be):.0f}s = "
      f"{pct(sum(float(r.get('seconds') or 0) for r in be), total)}")
    return "\n".join(O) + "\n"


def overview(laps: Path) -> str:
    lines = ["| 局 | 墙钟 | tap | 判断秒 | 判断占比 | 战斗秒 |", "|---|---|---|---|---|---|"]
    for d in sorted(laps.iterdir()):
        f = d / "events.jsonl"
        if not f.exists():
            continue
        try:
            rows = load_events(d)
        except Exception:
            continue
        if not rows:
            continue
        total = float(rows[-1]["t"])
        js = 0.0
        for r in rows:
            if r["kind"] == "team_plan":
                js += float(r.get("seconds") or 0)
            elif r["kind"] == "choice":
                js += float(r.get("耗时") or 0)
            elif r["kind"] in ("full_done", "full_cancelled"):
                js += float(r.get("seconds") or 0)
        bs = sum(float(r.get("seconds") or 0) for r in rows if r["kind"] == "battle_end")
        taps = sum(1 for r in rows if r["kind"] == "tap")
        lines.append(f"| {d.name} | {total / 60:.1f} 分 | {taps} | {js:.0f}s | {pct(js, total)} | {bs:.0f}s |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("lap", nargs="?", help="lap 目录（默认最新一局）")
    ap.add_argument("--all", action="store_true", help="所有局的总览表")
    ap.add_argument("--laps", default=str(LAPS_DEFAULT))
    ap.add_argument("--cpu", default=None, help="cpu_trace 的 csv（可选）")
    ap.add_argument("--out", default=None, help="markdown 写到哪里（默认 <lap>/report.md）")
    a = ap.parse_args(argv)
    laps = Path(a.laps)
    if a.all:
        text = overview(laps)
        print(text)
        return 0
    lap = Path(a.lap) if a.lap else max((d for d in laps.iterdir() if (d / "events.jsonl").exists()),
                                        key=lambda d: d.stat().st_mtime)
    cpu = Path(a.cpu) if a.cpu else latest_cpu()
    text = report(lap, cpu)
    out = Path(a.out) if a.out else (lap / "report.md")
    try:
        out.write_text(text, encoding="utf-8")
    except OSError:
        out = Path.cwd() / "report.md"
        out.write_text(text, encoding="utf-8")
    print(text)
    print(f"\n（已写入 {out}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
