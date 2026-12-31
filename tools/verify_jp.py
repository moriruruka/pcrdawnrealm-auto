"""用本机计算器的副本复查日服首领和 HELL。仅在手动运行时调用，不接触账号与游戏。"""

from __future__ import annotations
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request
import argparse
import hashlib
import zipfile
import json
import re
import sys
import shutil
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from longniang_pcr.sim import gamedata as gd, install, jp_reference as jp, request, server  # noqa: E402
from longniang_pcr.sim.labyrinth_reference import require  # noqa: E402

# 此实验只对已审查的这版原始数据开放，在专用临时副本里按楼层隔离。
TESTED_SHA = "ef7b69b24e3388ce772a503ae7398c9890254d089953bd6d486d2c5d93fb489f"
MODELS = {4: {313710: 313709, 313903: 313902}, 5: {313711: 313709, 313903: 313902}}


def _copy_db(source, folder, floor):
    """只创建新文件。每轮独立拷贝，禁止原地更改已归档的库。"""
    dst = folder / ("jp" + source.release.version + ".db")
    with (source.folder / "master.db").open("rb") as src, dst.open("xb") as fp:
        shutil.copyfileobj(src, fp)
    require(jp._sha(dst) == source.release.sha256, "日服库副本核对失败")
    if not floor:
        return {}
    require(source.release.sha256 == TESTED_SHA and floor in MODELS, "该版本没有经过共用模型的检查")
    with closing(sqlite3.connect(dst)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        require(
            not db.execute("select name from sqlite_schema where type='trigger'").fetchone(), "意外的触发器"
        )

        def rows(table, uid, ignore=()):
            return [
                {k: v for k, v in dict(r).items() if k != "unit_id" and k not in ignore}
                for r in db.execute(f"select * from {table} where unit_id=?", (uid,))
            ]

        verified = {}
        for uid, prefab in MODELS[floor].items():
            require(rows("unit_enemy_data", uid)[0]["prefab_id"] == prefab, "模型编号变化")
            for table, ignore in [
                ("unit_enemy_data", ("comment",)),
                ("unit_attack_pattern", ("pattern_id",)),
                ("enemy_enable_voice", ()),
                ("enemy_tag_data", ()),
            ]:
                require(rows(table, uid, ignore) == rows(table, prefab, ignore), f"{table} 不可共用")
            skills = rows("unit_skill_data", uid)[0]
            # 不能简单套用旧敌人。为目标模型绑定这一层自己的技能和动作替换表。
            for table in ("unit_skill_data", "action_pattern_rail_replace"):
                old = rows(table, uid)
                for orig, new in ((prefab, -prefab), (uid, prefab), (-prefab, uid)):
                    db.execute(f"update {table} set unit_id=? where unit_id=?", (new, orig))
                require(rows(table, prefab) == old, "技能或动作替换不完整")
            changed = db.execute(
                "update labyrinth_enemy_parameter set unit_id=? where unit_id=? and "
                "(enemy_id/100000)%10=? returning enemy_id",
                (prefab, uid, floor),
            ).fetchall()
            require(len(changed) == 1, "目标敌人数不符")
            verified[str(changed[0][0])] = {"unit": uid, "model": prefab, "skills": skills}
        return verified


def _check_binding(cache, verified):
    """确认模拟程序实际载入的技能编号。"""
    saved = list(cache.glob("cache_*.json"))
    require(len(saved) == 1, "找不到唯一的本轮缓存")
    enemies = json.loads(saved[0].read_text("utf8"))["labyrinthEnemyParameterDic"]
    for eid, expect in verified.items():
        enemy = enemies[eid]
        require(enemy["unit_id"] == expect["model"], "计算器模型与本轮不符")
        actual = enemy["skillData"]["raw_data"]
        for k, v in expect["skills"].items():
            if k.startswith(("union_burst", "main_skill_", "ex_skill_")) and v:
                require(actual.get(k) == v, f"计算器技能 {eid} {k} 不符")


def _idle(root):
    require(
        not any((root / "state" / p).exists() for p in ("desktop.lock", "sim_server.json")),
        "请在退出桌面程序后单独复测，保留正在运行的任务。",
    )


def _run_case(srv, data, account, template, cat, d, qid, seed, floor):
    q = cat.quests[qid]
    # HELL 仅在这份内存数据中加入，与国服 GameData 及其快照无关。
    if qid not in data.quests and q["quest_type"] == 4:
        members = tuple(gd.Enemy(e["enemy_id"], e["name"], e["unit_id"], e["hp"]) for e in cat.party(qid))
        data.quests[qid] = gd.Quest(
            qid, "hell", qid // 100000 % 10, q["wave_group_id"], members, q["reward_id"], q["limit_time"]
        )
    quest = data.quests[qid]
    enemy = quest.main
    require(enemy.id == q["wave_group_id"] and enemy.hp == cat.main(qid)["hp"], "主敌人与资料不符")
    models = MODELS.get(floor, {})
    if floor:
        require(
            qid // 100000 % 10 == floor
            and d >= 6
            and all(e.unit not in models.values() for e in quest.enemies),
            "本轮模型仅供所选楼层专用",
        )
    model = models.get(enemy.unit, enemy.unit)
    obj = request.build(replace(template, quest=qid, difficulty=d, seed=seed), account, data, True)
    req = Request(
        srv.url + "/simulate", data=json.dumps([obj]).encode(), headers={"Content-Type": "application/json"}
    )
    with server.open_local(req, timeout=90) as response:
        results = json.loads(response.read())
    require(len(results) == 1, "战斗结果缺失")
    o = request.read(results[0], (enemy.id, model))
    row = dict(
        id=qid,
        d=d,
        kind=quest.kind,
        expected=enemy.hp,
        unit=enemy.unit,
        model=model,
        limit=obj["BattleTime"],
        ok=bool(o.ok and o.frames > 0 and o.seed == seed),
        actual=o.boss_hp,
        frames=o.frames,
        damage=o.damage,
        result=o.result,
        seed=seed,
    )
    if not row["ok"]:
        row["error"] = "未取得完整战斗结果" if o.ok else "模拟程序返回失败"
    return row


def _run(temp, cache, source, cn, stage, data, account, template, floor, seeds, watch):
    checked = _copy_db(source, cache, floor)
    version = source.release.version
    jp_id = int(version)
    options = dict(
        CharacterVersionJP=jp_id,
        BossVersionJP=jp_id,
        BossVersionCN=int(cn),
        useJP=True,
        useLatestProd=False,
        useQA=False,
        newAB=False,
    )
    info = server.find_exe(temp / "server")
    require(info, "未找到本机模拟程序的副本")
    srv = server.Server(
        info, "127.0.0.1", 23665, temp / f"{stage}.log", version_data=options, persistent_path=str(cache)
    )
    rows = []
    try:
        watch()
        srv.start()
        require(srv.wait_ready(160, lambda _: watch()), "本机模拟程序预热失败。" + srv.log_reason())
        require(set(srv.data_versions()) == {version, cn}, "模拟程序实际载入的版本不符")
        cat = source.catalog
        for d in sorted(cat.levels):
            for qid in cat.bosses[d] + cat.hell(d):
                if floor and (qid // 100000 % 10 != floor or d < 6):
                    continue
                for seed in seeds:
                    watch()
                    rows.append(_run_case(srv, data, account, template, cat, d, qid, seed, floor))
        if floor:
            _check_binding(cache, checked)
    finally:
        srv.stop()
    return rows


# 本机已完成试算的版本留有一份精简的资源缓存，仅供独立试验复用。
CACHE_SHA = "d81644aa5c3031d60aa676249a67e129830281ad5e5459531a9b54d568b63da5"


def _restore_trial_cache(root, cache, release, tag):
    if (release.version, release.sha256, tag) != ("10071920", TESTED_SHA, "v2.11.1"):
        return False
    path = root / ".build/jp/trial-cache-2.11.1-10071920.zip"
    if not path.is_file() or path.stat().st_size > 48 * 1024**2:
        return False
    with path.open("rb") as fp:
        if hashlib.file_digest(fp, "sha256").hexdigest() != CACHE_SHA:
            return False
        fp.seek(0)
        with zipfile.ZipFile(fp) as z:
            for item in z.infolist():
                name = item.filename
                require(
                    name == "manifest_10071920.json"
                    or re.fullmatch(r"\.ABExt2/jp10071920/[a-zA-Z0-9_]+(?:\.cysp)?\.unity3d", name),
                    "试算资源文件名不符",
                )
                dst = cache / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                with z.open(item) as inp, dst.open("xb") as out:
                    shutil.copyfileobj(inp, out)
    return True


def verify(source, engine, assets, cn, tag, seeds, shared=False, root=ROOT):
    def watch():
        _idle(root)

    watch()
    require(re.fullmatch(r"[0-9]{12}", cn), "缺少可读取的国服库")
    if shared:
        require(
            tag == "v2.11.1" and source.release.sha256 == TESTED_SHA,
            "共用模型实验只检查过 v2.11.1 与日服 10071920",
        )
    version = source.release.version
    data = gd.read_db(source.folder / "master.db", version)
    template = install.health_request(data)[0]
    require(len(template.team) == 5 and all(u in data.npc for u in template.team), "体检队伍缺少 NPC")
    account = install.health_account(data)
    report = dict(
        version=version,
        sha256=source.release.sha256,
        engine=tag,
        cn=cn,
        team=list(template.team),
        seeds=list(seeds),
        raw=[],
        shared=[],
    )
    tmp = root / ".build"
    tmp.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=tmp, prefix="jp-check-") as folder:
        temp = Path(folder)
        shutil.copytree(engine, temp / "server")
        cache = temp / "data"
        cache.mkdir()
        names = [f"prod{cn}.db", f"manifest_ob{cn}.json"]
        if _restore_trial_cache(root, cache, source.release, tag):
            print("已核对并复用本机留存的试算资源。", file=sys.stderr, flush=True)
        else:
            names.extend((f"manifest_{version}.json", "Pool", f".ABExt2/jp{version}"))
        for name in names:
            src = assets / name
            if src.is_dir():
                shutil.copytree(src, cache / name)
            elif src.exists():
                shutil.copy2(src, cache / name)
            else:
                require(name not in (f"prod{cn}.db", f"manifest_ob{cn}.json"), "缺少国服原库或清单")
        for floor in (0, 4, 5) if shared else (0,):
            stage = f"floor-{floor}" if floor else "raw"
            group = "shared" if floor else "raw"
            rows = _run(temp, cache, source, cn, stage, data, account, template, floor, seeds, watch)
            report[group].extend(rows)
            transfers = server.read_log(temp / f"{stage}.log").count("downloading from ")
            print(f"{stage}    日志内资源下载请求 {transfers} 次", file=sys.stderr, flush=True)
            print(
                f"{stage}    {sum(r['ok'] for r in rows)} / {len(rows)} 有结果", file=sys.stderr, flush=True
            )
            # 只在本次新建的临时目录里轮换。每轮都重新生成计算器的内存缓存。
            for path in [cache / f"jp{version}.db", *cache.glob("cache_*.json")]:
                path.rename(temp / (stage + "-" + path.name))
    require(jp._sha(source.folder / "master.db") == source.release.sha256, "原始文件发生变化")
    if shared:
        old = {(r["id"], r["seed"]): r for r in report["raw"]}
        controls = [r for r in report["shared"] if r["model"] == r["unit"]]
        report["controls"] = len(controls)
        report["identical"] = sum(r == old[r["id"], r["seed"]] and r["ok"] for r in controls)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__ + " 计算器缺少资源时可能联网补齐。")
    parser.add_argument("--version", default="", help="选择已保存日服版本，默认最新")
    parser.add_argument("--shared-models", action="store_true", help="额外复查按楼层绑定模型的专用副本")
    parser.add_argument("--seeds", nargs="+", type=int, default=[666], help="固定随机种子")
    parser.add_argument("--json", action="store_true", help="输出逐场 JSON")
    args = parser.parse_args()
    require(
        1 <= len(args.seeds) <= 12
        and len(set(args.seeds)) == len(args.seeds)
        and all(0 < i < 2**31 for i in args.seeds),
        "需要 1～12 个不同的正整数种子",
    )
    home = ROOT / "state" / "jp_reference"
    source = jp.load(home, args.version) if args.version else jp.latest_local(home)
    require(source is not None, "请先在战斗数据页同步日服资料")
    calc = ROOT / "state" / "pcrcalc"
    tag = json.loads((calc / "current.json").read_text("utf8"))["tag"]
    require(re.fullmatch(r"v[0-9]+(?:\.[0-9]+){2,3}", tag), "无法辨认计算器版本")
    engine = calc / "versions" / tag[1:] / "server"
    assets = ROOT / "state" / "pcrcalc_data"
    cn = max(
        (p.stem[4:] for p in assets.glob("prod*.db") if re.fullmatch("prod[0-9]{12}", p.stem)), default=""
    )
    report = verify(source, engine, assets, cn, tag, args.seeds, args.shared_models)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"日服 {source.release.version}    PCRCalculator {tag}    固定 NPC 队伍，仅检查能否模拟。")
        for key, title in (("raw", "原库"), ("shared", "临时共用模型")):
            if not report[key]:
                continue
            for name, kind in (("首领", "boss"), ("HELL", "hell")):
                rows = [x for x in report[key] if x["kind"] == kind]
                print(f"{title}    {name}    {sum(x['ok'] for x in rows)} / {len(rows)} 次返回结果")
                fails = sorted({str(x["id"]) for x in rows if not x["ok"]})
                if fails:
                    print("  失败关卡    " + "、".join(fails))
        if args.shared_models:
            print(f"对照结果一致    {report['identical']} / {report['controls']}")
        print("结果包含战败和超时，不能表示通关率或国服实战表现。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError) as exc:
        raise SystemExit(f"日服复测未完成。{exc}") from exc
