"""日服参考库自测。数据库、三版归档和试算结果全在临时目录合成。"""

from __future__ import annotations
from contextlib import closing
from dataclasses import asdict, replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
from longniang_pcr.sim import jp_reference as jp, labyrinth_reference as ref  # noqa: E402
import verify_jp  # noqa: E402


def synthetic(path, history=None):
    with closing(sqlite3.connect(path)) as db, db:
        for table, fields in ref.COLUMNS.items():
            db.execute(f"create table labyrinth_{table} ({','.join(fields)})")

        def add(name, *values):
            db.execute(f"insert into labyrinth_{name} values ({','.join('?' for _ in values)})", values)

        db.execute("create table unit_data (unit_id,unit_name)")
        for i in range(250):
            add("npc_unit_data", 100101 + i, "2026/08/31 00:00:00" if i == 0 else "2026/07/10 00:00:00", 1)
            db.execute("insert into unit_data values (?,?)", (100101 + i, "凛"))

        def wave(w, unit, level):
            add("enemy_parameter", w, "テスト" + str(unit), unit, level, 1_000_000, 100, 200, 0, 125, 15)
            add("wave_group_data", w, 0, 0, w, 0, 0)

        wave(999, 101, 2)
        for k in range(1464 if history else 250):
            add("quest_data", 770110000 + k, 1, 999, 90, 111)
        for d in range(1, 11):
            add("difficulty_data", d, 100 + d * 20, d, 12)
            add("difficulty_effect", d, d, "HELL" if d >= 5 else "戦闘", "text")
            add("difficulty_enemy_data", d, 999, 0)
            limit = 85 if d == 10 else 90
            for floor in (3, 5):
                if floor == 5 and d == 1:
                    continue
                for j in range(5):
                    w = 770000000 + floor * 100000 + 30000 + max(2, d) * 500 + j * 100 + 1
                    if not (d == 2 and floor == 3):
                        wave(w, 300000 + floor * 100 + j, max(d, 2) * 50)
                    reward = 553 if floor == 5 and d >= 5 else d * 100 + floor * 10 + 3
                    add("quest_data", w + int(floor == 3 and d == 2), 3, w, limit, reward)
            if d >= 5 and not history:
                for area in (4, 5):
                    w = 770000000 + area * 100000 + 20000 + (0 if d == 5 else 1000) + 1
                    if d in (5, 6):
                        wave(w, 313709, 500)
                    add("quest_data", w + d - 1, 4, w, limit, (3 if d == 5 else d) * 100 + area * 10 + 4)
        if history == "before":
            db.execute("update labyrinth_difficulty_effect set effect_name='通常'")
        if history in ("after", "recent"):
            # HELL 的关卡号和波次号不同。第四、五层复用模型，技能指向各自波次的援军。
            for floor, uid in [(4, 313710), (5, 313711)]:
                for slot, unit in enumerate((uid, 313903, 313709, 313902)):
                    w = 770022810 + floor * 100000 + slot * 100
                    wave(w, unit, 500)
                    if slot == 0:
                        wave(w - 8, 310001, 480)
                        db.execute("update labyrinth_wave_group_data set enemy_id_1=? where wave_group_id=?", (w-8, w))
                    for d in range(5 if slot < 2 else 6, 11):
                        add("quest_data", w + d - 10, 4, w, 90, (3 if d == 5 else d) * 100 + floor * 10 + 4)
        if history == "recent":
            for uid in (142001, 142101):
                add("npc_unit_data", uid, "2026/12/01 00:00:00", 1)
                db.execute("insert into unit_data values (?, ?)", (uid, str(uid)))
            add_skills(db)


def add_skills(db):
    """补齐新版本的技能列和关联表，难度效果使用单独的攻击动作。"""
    for i in range(1, 11):
        db.execute(f"alter table labyrinth_enemy_parameter add column main_skill_lv_{i} default 5")
    for i in range(2, 6):
        db.execute(f"alter table labyrinth_difficulty_enemy_data add column enemy_id_{i} default 0")
    db.executescript("""
        update labyrinth_enemy_parameter set unit_id=301206 where unit_id=300300;
        create table unit_enemy_data(unit_id, prefab_id);
        create table unit_attack_pattern(unit_id, pattern_id, loop_start, loop_end, atk_pattern_1);
        create table unit_skill_data(unit_id, union_burst, main_skill_1, main_skill_2);
        create table skill_data(skill_id, action_1, action_20, skill_cast_time);
        create table skill_action(action_id, action_type, action_detail_1, action_detail_2, action_value_3);
        create table labyrinth_skill_action_replace(action_id, action_type);
    """)
    targets = {313710: 770422802, 313711: 770522802}
    for (uid,) in db.execute("select distinct unit_id from labyrinth_enemy_parameter"):
        db.execute("insert into unit_enemy_data values (?, ?)", (uid, 313709 if uid in targets else uid))
        db.execute("insert into unit_attack_pattern values (?, ?, 1, 1, 1)", (uid, uid))
        skills = [uid * 10 + i for i in (1, 2, 3)]
        db.execute("insert into unit_skill_data values (?, ?, ?, ?)", (uid, *skills))
        for skill in skills:
            action = 299800701 if skill == 1011 else skill * 100 + 1
            db.execute("insert into skill_data values (?, ?, 0, 1)", (skill, action))
            db.execute("insert into skill_action values (?, 1, 0, ?, 1)",
                       (action, targets.get(uid, 0) if skill == skills[2] else 0))


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.home = root / "archive"
        self.path = root / "source.db"
        synthetic(self.path)
        self.now = jp.Release("10071920", "2026-12-24", jp._sha(self.path))
        self.old = replace(self.now, version="10070250", date="2026-08-12")

    def put(self, release=None):
        return jp.install(self.home, release or self.now, source=self.path)[0]

    def db_edit(self, sql):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(sql)

    def test_release_identity(self):
        def record(r):
            return dict(**asdict(r), region="jp", filename=r.filename, tag=r.tag, url=r.url)

        index = dict(
            repository=jp.REPO,
            compression="none",
            latest={"jp": record(self.now)},
            history=[record(self.old), record(self.now)],
        )
        self.assertEqual(jp.read_index(index), [self.now, self.old])
        for change in (
            dict(region="cn"),
            dict(filename="../file.db"),
            dict(version="../../1"),
            dict(url="https://example.org/fake"),
            dict(sha256="X" * 64),
            dict(date="2026-02-30"),
        ):
            with self.assertRaises(ValueError):
                jp.read_index(dict(index, history=[dict(record(self.now), **change)]))
        for issue in (
            dict(latest={"jp": record(self.old)}),
            dict(history=[record(self.now)] * 2),
            dict(repository="fake"),
            dict(compression="gzip"),
        ):
            with self.assertRaises(ValueError):
                jp.read_index(dict(index, **issue))
        for bad in (
            "http://github.com",
            "https://github.com.other",
            "https://github.com:1234",
            "https://github.com@evil.com",
            "https://a@github.com",
        ):
            with self.assertRaises(ValueError):
                jp._checked_url(bad, jp.ASSET_HOSTS)

    def test_correct_floor_and_hell(self):
        data = self.put().catalog
        self.assertEqual(len(data.bosses[1]), 5)
        self.assertEqual(len(data.bosses[2]), 10)
        self.assertNotEqual(data.bosses[1], data.bosses[2][:5])
        self.assertEqual([data.main(i) for i in data.bosses[1]], [data.main(i) for i in data.bosses[2][:5]])
        self.assertEqual(data.stats()["boss_waves"], 90)
        self.assertEqual(data.stats()["bosses"], 95)
        self.assertEqual([len(data.hell(d)) for d in (3, 4, 5, 10)], [0, 0, 2, 2])
        self.assertEqual(len(set(data.bosses[10]) & set(data.bosses[5])), 0)
        self.assertTrue(all(data.quests[i]["reward_id"] == 553 for i in data.bosses[10][5:]))
        self.assertTrue(all(data.quests[i]["limit_time"] == 85 for i in data.bosses[10]))
        self.assertEqual(data.last_npcs[0]["name"], "凛")
        self.assertTrue(data.partial)

    def test_differences_respect_names_and_waves(self):
        base = self.put().catalog
        other = ref.read_database(self.path)
        qid = base.bosses[10][5]
        e = other.main(qid)
        e["name"] = "中文别名"
        self.assertEqual(ref.compare(base, other)["bosses"]["changed"], [])
        e["hp"] += 1
        cmp = ref.compare(base, other)
        self.assertEqual(cmp["bosses"]["changed"], [qid])
        self.assertEqual(cmp["enemies"]["changed"], {e["enemy_id"]: ["hp"]})
        self.assertTrue(cmp["same_stage"])
        del other.quests[other.hell(9)[0]]
        self.assertFalse(ref.compare(base, other)["same_stage"])

    def test_bad_tables_and_damaged_links(self):
        base = self.path.read_bytes()
        for sql in (
            "drop table labyrinth_difficulty_data",
            "update labyrinth_quest_data set wave_group_id=42",
            "update labyrinth_wave_group_data set enemy_id_5='oops'",
            "update labyrinth_difficulty_data set score_rate=0",
            "delete from labyrinth_quest_data where quest_type=4 and reward_id=1054",
            "update labyrinth_enemy_parameter set level=1 where enemy_id>770330000",
            "drop table labyrinth_npc_unit_data; create view labyrinth_npc_unit_data as select 1",
            "update labyrinth_difficulty_effect set difficulty='x'",
            "update labyrinth_quest_data set reward_id=null",
        ):
            with self.subTest(sql=sql):
                self.path.write_bytes(base)
                self.db_edit(sql)
                with self.assertRaises(ValueError):
                    ref.read_database(self.path)

    def test_idempotent_no_downgrade_or_overwrite(self):
        self.put()
        with patch.object(jp, "_fetch", side_effect=AssertionError("no download")):
            with patch.object(jp, "releases", return_value=[self.now, self.old]):
                self.assertFalse(jp.update(self.home)[1])
            with patch.object(jp, "releases", return_value=[self.old]):
                with self.assertRaises(ValueError):
                    jp.update(self.home)
            with self.assertRaises(ValueError):
                self.put(replace(self.now, sha256="1" * 64))
        self.assertEqual(jp.local_versions(self.home), [self.now.version])

    def test_stream_truncated_wrong_checksum_and_network_failure(self):
        old = self.put(self.old)
        for data in (b"", b"fake", self.path.read_bytes()[:-20]):
            with patch.object(jp, "_fetch", return_value=BytesIO(data)), self.assertRaises(ValueError):
                jp.install(self.home, self.now)
        with patch.object(jp, "_fetch", side_effect=TimeoutError("offline")), self.assertRaises(RuntimeError):
            jp.update(self.home)
        with patch.object(jp, "DB_LIMIT", 128), self.assertRaises(ValueError):
            self.put()
        self.assertEqual(list(self.home.iterdir()), [old.folder])
        self.assertEqual(jp.latest_local(self.home).release, self.old)
        with patch.object(jp, "_fetch", return_value=BytesIO(self.path.read_bytes())):
            self.assertTrue(jp.install(self.home, self.now)[1])
        self.assertEqual(jp.local_versions(self.home), [self.now.version, self.old.version])

    def test_corruption_falls_back_and_reinstalls(self):
        self.put(self.old)
        new = self.put()
        (new.folder / "labyrinth.json").write_text("{}", "utf8")
        used = jp.latest_local(self.home)
        self.assertEqual(used.release, self.old)
        self.assertIn(self.now.version, used.warning)
        self.put()
        self.assertEqual(jp.latest_local(self.home).release, self.now)
        self.assertEqual(len(list(self.home.glob(".broken-*"))), 1)
        (new.folder / "master.db").write_bytes(b"invalid")
        self.assertEqual(jp.latest_local(self.home).release, self.old)
        self.assertEqual(jp._sha(self.path), self.now.sha256)

    def test_new_release_fails_before_replacement(self):
        old = self.put(self.old)
        self.db_edit("drop table labyrinth_quest_data")
        with self.assertRaises(ValueError):
            self.put(replace(self.now, sha256=jp._sha(self.path)))
        self.assertEqual(list(self.home.iterdir()), [old.folder])
        self.assertEqual(jp.latest_local(self.home).release, self.old)
        with self.assertRaises(ValueError):
            jp.load(self.home, "../" + self.old.version)

    def test_current_cn_only_and_never_read_during_write(self):
        path = self.home.parent / "prod202612111840.db"
        path.write_bytes(self.path.read_bytes())
        self.assertIsNone(ref.local_cn(path.parent, "202612121840")[1])
        self.assertIsNotNone(ref.local_cn(path.parent, "202612111840")[1])
        Path(str(path) + "-wal").touch()
        self.assertIsNone(ref.local_cn(path.parent)[1])

    def test_invalid_or_unrelated_local_trial_cache_is_ignored(self):
        root = self.home.parent
        cache = root / "empty"
        cache.mkdir()
        pack = root / ".build/jp/trial-cache-2.11.1-10071920.zip"
        pack.parent.mkdir(parents=True)
        pack.write_bytes(b"not a ready resource")
        known = replace(self.now, sha256=verify_jp.TESTED_SHA)
        for item, tag in ((self.now, "v2.11.1"), (known, "v2.11.2"), (known, "v2.11.1")):
            self.assertFalse(verify_jp._restore_trial_cache(root, cache, item, tag))
        self.assertFalse(list(cache.iterdir()))

    def test_model_trial_disabled_for_unknown_snapshot(self):
        local = self.put()
        tmp = self.home / "test"
        tmp.mkdir()
        with self.assertRaises(ValueError):
            verify_jp._copy_db(local, tmp, 4)
        self.assertEqual(jp._sha(local.folder / "master.db"), self.now.sha256)
        with self.assertRaises(FileExistsError):
            verify_jp._copy_db(local, tmp, 0)

    def test_historical_result_needs_matching_database(self):
        local = self.put()
        path = self.home / "report.json"
        q = local.catalog.bosses[5][0]
        row = dict(id=q, seed=666, ok=True, frames=1000, expected=local.catalog.main(q)["hp"])
        data = dict(
            version=local.release.version,
            sha256=local.release.sha256,
            engine="v2.11.1",
            seeds=[666],
            raw=[row],
            shared=[],
        )

        def check(**changes):
            path.write_text(json.dumps(dict(data, **changes)), "utf8")
            return jp.trial_results(local, path)[1]

        self.assertEqual(check(), {q: "原库可算"})
        self.assertEqual(check(sha256="0" * 64), {})
        self.assertEqual(check(seeds=[666, 667]), {})
        self.assertEqual(check(raw=[row, row]), {})
        self.assertEqual(check(raw=[dict(row, expected=0)]), {})
        self.assertEqual(
            check(raw=[dict(row, ok=False)], shared=[row], controls=1, identical=1), {q: "仅试验可算"}
        )
        self.assertEqual(
            check(raw=[dict(row, ok=False)], shared=[row], controls=1, identical=0), {q: "有失败"}
        )


class ArchiveRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.archive = cls.root / "archive"
        for version, stage in [("10070200", "before"), ("10070250", "after"), ("10071920", "recent")]:
            src = cls.root / f"{stage}.db"
            synthetic(src, stage)
            item = jp.Release(version, "2026-12-24", jp._sha(src))
            jp.install(cls.archive, item, source=src)
        recent = jp.load(cls.archive, "10071920")
        report = dict(version=recent.release.version, sha256=recent.release.sha256, engine="v2.11.1",
                      seeds=[666], raw=[], shared=[], controls=1, identical=1)
        cat = recent.catalog
        for d in cat.levels:
            for qid in cat.bosses[d] + cat.hell(d):
                enemy = cat.main(qid)
                shared = d > 5 and enemy["unit_id"] in {313710, 313711, 313903}
                row = dict(id=qid, seed=666, ok=not shared, frames=1000, expected=enemy["hp"])
                report["raw"].append(row)
                if shared:
                    report["shared"].append(dict(row, ok=True))
        cls.report = cls.root / "docs/verification/日服模拟.json"
        cls.report.parent.mkdir(parents=True)
        cls.report.write_text(json.dumps(report), "utf8")

    def test_shared_model_has_floor_dependent_skill(self):
        from longniang_pcr.sim.labyrinth_skills import details

        recent = jp.load(self.archive, "10071920")
        scope = recent.catalog.combat["enemies"]
        self.assertFalse(scope["omitted"])
        counts = {t: len(f) for t, f in scope["tables"].items()}
        self.assertEqual(
            [counts[t] for t in ("unit_enemy_data", "unit_attack_pattern", "skill_data", "skill_action")],
            [16, 16, 48, 48],
        )
        for i, uid, skill, target in [
            (770422810, 313710, 3137103, 770422802),
            (770522810, 313711, 3137113, 770522802),
        ]:
            main = details(recent.catalog, i)[0]
            self.assertEqual((main["unit"], main["model"]), (uid, 313709))
            second = next(x for x in main["skills"] if x["slot"] == "技能 2")
            self.assertEqual(second["skill"], skill)
            self.assertEqual(second["actions"][0]["action_detail_2"], target)
        for d in recent.catalog.levels:
            for qid in recent.catalog.bosses[d] + recent.catalog.hell(d):
                party = details(recent.catalog, qid)
                self.assertEqual(party[0]["id"], recent.catalog.main(qid)["enemy_id"])
                self.assertEqual(len(party), len(recent.catalog.party(qid)))

    def test_comparison_keeps_difficulty_skills_separate(self):
        from copy import deepcopy
        from longniang_pcr.sim import labyrinth_skills as skills

        raw = jp.load(self.archive, "10071920").catalog.combat
        alt = deepcopy(raw)
        alt["effects"]["tables"]["skill_action"][299800701]["action_value_3"] += 1
        effect = skills.compare(raw, alt)
        self.assertEqual(
            effect["effects"]["tables"]["skill_action"]["changed"], {299800701: ["action_value_3"]}
        )
        self.assertFalse(any(x["changed"] for x in effect["enemies"]["tables"].values()))
        unit = alt["enemies"]["tables"]["skill_data"][3012061]
        del unit["action_20"]
        diff = skills.compare(raw, alt)["enemies"]["tables"]["skill_data"]
        self.assertTrue(diff["columns_differ"])
        self.assertFalse(diff["changed"])
        unit["action_20"] = 25
        diff = skills.compare(raw, alt)["enemies"]["tables"]["skill_data"]
        self.assertEqual(diff["changed"], {3012061: ["action_20"]})

    def test_cli_keeps_aliases_and_verifications_separate(self):
        import jp_library

        local = jp.load(self.archive, "10071920")
        with patch.object(jp_library, "ROOT", self.root), patch.object(
            jp_library.ref, "names_for", return_value={301206: "本机别名"}
        ):
            result = jp_library.analyze(local, "", None, "")
        first = result["levels"][-1]["rows"][0]
        self.assertEqual(first["name"], "本机别名")
        self.assertEqual(first["trial"], "原库可算")
        self.assertEqual(first["combat"][0]["unit"], 301206)

    def test_preserved_versions(self):
        before, after, recent = [jp.load(self.archive, v) for v in ("10070200", "10070250", "10071920")]
        self.assertTrue(before.catalog.partial)
        self.assertFalse(recent.catalog.partial)
        self.assertEqual([len(r.catalog.quests) for r in (before, after, recent)], [1559, 1603, 1603])
        self.assertEqual([r.catalog.stats()["bosses"] for r in (before, after, recent)], [95] * 3)
        self.assertEqual([r.catalog.stats()["hell"] for r in (before, after, recent)], [0, 44, 44])
        self.assertEqual([len(recent.catalog.hell(i)) for i in range(1, 11)], [0, 0, 0, 0, 4, 8, 8, 8, 8, 8])
        self.assertEqual(recent.release.sha256, jp._sha(self.root / "recent.db"))
        self.assertEqual(len(recent.catalog.enemies), 101)
        self.assertEqual({x["id"] for x in recent.catalog.last_npcs}, {142001, 142101})
        path = self.report
        self.assertFalse(jp.trial_results(before, path)[1])
        labels = jp.trial_results(recent, path)[1]
        self.assertEqual(len(labels), 139)
        self.assertEqual(sum(label == "原库可算" for label in labels.values()), 119)
        self.assertEqual(sum(label == "仅试验可算" for label in labels.values()), 20)
        self.assertTrue(
            all(labels[i] == "原库可算" for d in recent.catalog.levels for i in recent.catalog.bosses[d])
        )
        self.assertEqual(
            {recent.catalog.main(i)["unit_id"] for i, v in labels.items() if v == "仅试验可算"},
            {313710, 313711, 313903},
        )


if __name__ == "__main__":
    unittest.main()
