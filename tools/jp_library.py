"""独立日服资料，默认只读本机。运行 --help 查看联网、导入、核对方式。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from longniang_pcr.sim import jp_reference as jp, labyrinth_reference as ref  # noqa: E402

HOME = ROOT / "state" / "jp_reference"


def analyze(local, cn_version, cn, note):
    from longniang_pcr.sim.labyrinth_skills import details

    cat = local.catalog
    names = ref.names_for(cn)
    stats = cat.stats()
    trial, labels = jp.trial_results(local, ROOT / "docs/verification/日服模拟.json")
    out = dict(
        version=local.release.version,
        date=local.release.date,
        sha256=local.release.sha256,
        source=local.release.url,
        summary=stats,
        notice=local.warning,
        cn=cn_version,
        cn_note=note,
        trial=trial,
        levels=[],
    )
    if cn:
        out["comparison"] = ref.compare(cn, cat)
    for d in sorted(cat.levels):
        quests = cat.bosses[d] + cat.hell(d)
        points = cat.levels[d]["score_rate"]
        detail = dict(level=d, score_rate=points, rows=[])
        for qid in quests:
            q = cat.quests[qid]
            e = cat.main(qid)
            detail["rows"].append(
                dict(
                    quest_id=qid,
                    floor=qid // 100000 % 10,
                    kind=ref.KINDS[q["quest_type"]],
                    name=ref.display_name(e, names),
                    jp_name=e["name"],
                    unit_id=e["unit_id"],
                    level=e["level"],
                    hp=e["hp"],
                    time=q["limit_time"],
                    wave=q["wave_group_id"],
                    trial=labels.get(qid, "未复测"),
                    enemies=[x["enemy_id"] for x in cat.party(qid)],
                    combat=details(cat, qid),
                )
            )
        out["levels"].append(detail)
    return out


def show(r, level):
    s = r["summary"]
    print(
        f"日服 {r['version']}    {r['date']}    难度 1～{s['levels']}    {s['quests']:,} 关    NPC {s['npc']} 人"
    )
    print(
        f"首领 {s['bosses']} 条 / {s['boss_waves']} 个波次    HELL {s['hell']} 条 / {s['hell_waves']} 个波次"
    )
    for t in (r["notice"], r["cn_note"], "部分技能列缺少名称，仅比较已知列。" if s["partial"] else ""):
        if t:
            print(t)
    if "comparison" in r:
        c = r["comparison"]
        print(
            f"国服 {r['cn']}    共有 {c['quests']['shared']} 关    日服额外 {len(c['quests']['only_reference'])} 关"
        )
        print(
            f"共有首领关 {c['bosses']['shared']} 条    关卡、波次或已命名敌方数值不同 {len(c['bosses']['changed'])} 条"
        )
        print(f"全表共有敌人中参数不同 {len(c['enemies']['changed'])} 条。其他表和引擎仍可能影响战斗。")
    if r["trial"]:
        print("历史试算    " + r["trial"] + "，仅检查能否返回结果")
    for block in r["levels"]:
        d = block["level"]
        if level and d != level:
            continue
        rows = block["rows"]
        print(
            f"难度 {d:2d}    倍率 ×{block['score_rate'] / 100:g}    首领 {sum(e['kind'] == '首领' for e in rows)} 条"
            f"    HELL {sum(e['kind'] == 'HELL' for e in rows)} 条    限时 {','.join(map(str, sorted({e['time'] for e in rows})))} 秒"
        )
        if level:
            for e in rows:
                print(
                    f"  {e['quest_id']}   第 {e['floor']} 层   {e['kind']}   {e['name']}   Lv.{e['level']}   HP {e['hp']:,}   {e['trial']}"
                )
    print("仅供对照，未更改计算器缓存、国服难度、选队或结算设置。")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true", help="列出本机资料")
    group.add_argument("--remote", action="store_true", help="查询公开版本清单")
    group.add_argument("--update", action="store_true", help="校验并下载日服资料")
    group.add_argument(
        "--import-db", type=Path, help="按在线清单校验指定日服 .db 并导入，需同时指定 --version"
    )
    p.add_argument("--version", default="", help="8 位日服编号，省略时使用最新版本")
    p.add_argument("--difficulty", type=int, help="列出对应难度的首领和 HELL")
    p.add_argument("--cn", default="", help="指定本地国服版本，不填使用最近的国服缓存")
    p.add_argument("--json", action="store_true", help="查看或更新后输出 JSON")
    args = p.parse_args()
    if args.version and not jp.is_version(args.version):
        p.error("需要 8 位日服编号")
    if args.list:
        for version in jp.local_versions(HOME):
            try:
                local = jp.load(HOME, version)
                s = local.catalog.stats()
                print(
                    f"{version}    {local.release.date}    难度 1～{s['levels']}    首领 {s['bosses']}    HELL {s['hell']}"
                )
            except (ValueError, sqlite3.Error, OSError) as e:
                print(f"{version}    复查失败   {e}")
        return
    if args.remote:
        for r in jp.releases():
            print(r.version, r.date, r.sha256)
        return
    if args.import_db:
        item = next((r for r in jp.releases() if r.version == args.version), None) if args.version else None
        if not item:
            p.error("导入需同时用 --version 指定清单中存在的日服版本")
        local, _ = jp.install(HOME, item, source=args.import_db)
    elif args.update:
        local, _ = jp.update(HOME, args.version)
    else:
        local = jp.load(HOME, args.version) if args.version else jp.latest_local(HOME)
    if not local:
        p.error("本机还没有独立日服库，可用 --update 下载。")
    if args.difficulty is not None and args.difficulty not in local.catalog.levels:
        p.error("难度超出该版范围")
    report = analyze(local, *ref.local_cn(ROOT / "state/pcrcalc_data", args.cn))
    if args.json:
        if args.difficulty:
            report["levels"] = [x for x in report["levels"] if x["level"] == args.difficulty]
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        show(report, args.difficulty)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        raise SystemExit(f"日服资料操作失败。{exc}") from exc
