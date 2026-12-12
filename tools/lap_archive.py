r"""把一局的实测数据整套归档：事件流、截图、报告、采样、缓存增量，方便以后做离线仿真与改进。
用法：
  python tools\lap_archive.py                # 归档 src/logs/laps 下最新一局
  python tools\lap_archive.py <lap 目录>      # 指定一局
  python tools\lap_archive.py --all          # 全部归档（已存在的跳过）
产物：
  data\laps_archive\<lap>/            原样复制的日志目录（events.jsonl / log.txt / shots/）
  data\laps_archive\<lap>/report.md   tools/lap_report.py 生成的报表
  data\laps_archive\laps.jsonl        每局一行摘要，供后续统计/训练用
"""
from __future__ import annotations

import argparse
import os
import json
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = Path(os.environ.get("PCR_ROOT") or ROOT)
LAPS = SRC / "logs" / "laps"
ARCH = ROOT / "data" / "laps_archive"
CACHE = Path.home() / "AppData" / "Local" / "xinlongniang-pcr" / "sim_cache.sqlite"


def lap_summary(lap: Path) -> dict:
    ev = [json.loads(x) for x in (lap / "events.jsonl").open(encoding="utf-8", errors="replace") if x.strip()]
    kinds: dict[str, int] = {}
    for e in ev:
        kinds[e.get("kind")] = kinds.get(e.get("kind"), 0) + 1
    final = next((e for e in ev if e.get("kind") == "final_score"), None)
    last = next((e for e in reversed(ev) if e.get("kind") == "hud"), None)
    # choice 事件的键是中文（种类/模拟/耗时/可选/选），英文键是旧日志的兜底
    sims = sum(int(e.get("模拟") or e.get("sims") or 0) for e in ev if e.get("kind") == "choice")
    secs = sum(float(e.get("耗时") or e.get("seconds") or 0) for e in ev if e.get("kind") == "choice")
    kinds_judge: dict[str, int] = {}
    for e in ev:
        if e.get("kind") == "choice":
            k = str(e.get("种类") or e.get("what") or "?")
            kinds_judge[k] = kinds_judge.get(k, 0) + 1
    wall = float(ev[-1].get("t") or 0) if ev else 0.0
    battles = [e for e in ev if e.get("kind") == "battle_end"]
    return {
        "lap": lap.name,
        "wall_s": round(wall, 1),
        "taps": kinds.get("tap", 0),
        "swipes": kinds.get("swipe", 0),
        "sees": kinds.get("see", 0),
        "battles": len(battles),
        "battle_real_s": round(sum(float(b.get("seconds") or 0) for b in battles), 1),
        "judge_n": sum(1 for e in ev if e.get("kind") == "choice"),
        "judge_sims": sims,
        "judge_s": round(secs, 1),
        "judge_by": kinds_judge,
        "final_score": (final or {}).get("score"),
        "chars": (last or {}).get("chars"),
        "relics": (last or {}).get("relics"),
        "coins": (last or {}).get("coins"),
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime((lap / "events.jsonl").stat().st_mtime)),
    }


def cache_rows() -> int | None:
    try:
        db = sqlite3.connect(f"file:{CACHE}?mode=ro", uri=True)
        try:
            return int(db.execute("select count(*) from result").fetchone()[0])
        finally:
            db.close()
    except Exception:
        return None


def archive(lap: Path, force: bool = False) -> Path:
    ARCH.mkdir(parents=True, exist_ok=True)
    dst = ARCH / lap.name
    if dst.exists() and not force:
        print(f"  已归档，跳过：{lap.name}")
        return dst
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(lap, dst)
    # 报表
    try:
        subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "lap_report.py"), str(lap)],
                       check=False, capture_output=True, timeout=120)
        rep = lap / "report.md"
        if rep.is_file():
            shutil.copy2(rep, dst / "report.md")
    except Exception as exc:
        print(f"  报表生成失败（不影响归档）：{exc}")
    # 摘要
    row = lap_summary(dst)
    row["cache_rows"] = cache_rows()
    ledger = ARCH / "laps.jsonl"
    old = [json.loads(x) for x in ledger.open(encoding="utf-8")] if ledger.is_file() else []
    old = [r for r in old if r.get("lap") != row["lap"]] + [row]
    ledger.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in old) + "\n", encoding="utf-8")
    print(f"  归档：{lap.name}  {row}")
    return dst


def rebuild_ledger() -> int:
    """按已归档目录重建 laps.jsonl（原始目录是直接拷过来的、没有摘要的，也补上）。"""
    rows = []
    for d in sorted(ARCH.iterdir() if ARCH.is_dir() else []):
        if not d.is_dir() or not (d / "events.jsonl").is_file():
            continue
        rep = d / "report.md"
        if not rep.is_file():
            try:
                subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "lap_report.py"), str(d)],
                               check=False, capture_output=True, timeout=120)
                if (d / "report.md").is_file():
                    pass
            except Exception:
                pass
        row = lap_summary(d)
        row["cache_rows"] = None
        rows.append(row)
    (ARCH / "laps.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                     encoding="utf-8")
    for r in rows:
        print(f"  {r['lap']}  墙钟 {r['wall_s']:7.1f}s  点 {r['taps']:3d}  判断 {r['judge_n']:3d}次/"
              f"{r['judge_sims']:6d}场  分 {r['final_score']}")
    print(f"  共 {len(rows)} 局写进 {ARCH / 'laps.jsonl'}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("lap", nargs="?")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args(argv)
    if a.rebuild:
        return rebuild_ledger()
    if a.lap:
        archive(Path(a.lap), a.force)
        return 0
    dirs = sorted((p for p in LAPS.iterdir() if p.is_dir() and (p / "events.jsonl").is_file()),
                  key=lambda p: p.name)
    if not dirs:
        print("没有可归档的局")
        return 1
    now = time.time()
    for d in dirs if a.all else dirs[-1:]:
        hot = now - (d / "events.jsonl").stat().st_mtime < 120
        if hot and not a.force:
            print(f"  这一局还在写（{d.name}），等它跑完再归档；要强行归档加 --force")
            continue
        archive(d, a.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
