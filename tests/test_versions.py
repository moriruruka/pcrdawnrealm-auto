"""版本对照与日服参考，使用临时 SQLite 文件。"""
from pathlib import Path
from types import SimpleNamespace as Obj
import hashlib
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from longniang_pcr.sim import versions


def fixture(path, statements):
    db = sqlite3.connect(path)
    try:
        db.executescript(statements)
        db.commit()
    finally:
        db.close()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class VersionChecks(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)

    def test_cn_compares_content_despite_column_and_row_reordering(self):
        a, b = self.root / "prod1.db", self.root / "prod2.db"
        fixture(a, """
            CREATE TABLE labyrinth_difficulty_data (difficulty int, name text);
            INSERT INTO labyrinth_difficulty_data VALUES (5,'a'), (2,'b');
            CREATE TABLE labyrinth_quest_data (q int);
            INSERT INTO labyrinth_quest_data VALUES (1),(1),(2);
        """)
        fixture(b, """
            CREATE TABLE labyrinth_difficulty_data (name text, difficulty int);
            INSERT INTO labyrinth_difficulty_data VALUES ('b',2),('a',5);
            CREATE TABLE labyrinth_quest_data (q int);
            INSERT INTO labyrinth_quest_data VALUES (1),(2),(2);
        """)
        before = [digest(a), digest(b)]
        got = versions.compare_tables(a, b)
        self.assertEqual(got["difficulty_data"]["state"], "一致")
        self.assertEqual(got["quest_data"]["state"], "有变化")
        self.assertEqual(got["enemy_parameter"]["state"], "无法核对")
        self.assertEqual(before, [digest(a), digest(b)])

    def test_unavailable_jp_and_corrupt_previous_do_not_block(self):
        gd = Obj(quests={}, version="202612111840", npc={})
        self.assertIn("notice", versions.jp_info(gd, self.root))
        (self.root / "cn_202611302102.json").write_text("{}", "utf8")
        (self.root / "cn_202612191111.json").write_text("{}", "utf8")
        self.assertIn("notice", versions.cn_change(gd, self.root, self.root))
        with self.assertRaises(sqlite3.Error):
            versions._open(self.root / "missing.db")
        self.assertFalse((self.root / "missing.db").exists())

    def test_newest_readable_jp_only_and_no_import(self):
        gd = Obj(quests={1: True}, npc={10: 1})
        jp = self.root / "jp10067700.db"
        fixture(jp, """
            CREATE TABLE labyrinth_difficulty_data(difficulty int);
            INSERT INTO labyrinth_difficulty_data VALUES (1),(2),(5);
            CREATE TABLE labyrinth_quest_data(quest_id int);
            INSERT INTO labyrinth_quest_data VALUES (1),(2);
            CREATE TABLE labyrinth_npc_unit_data(unit_id int,start_time text);
            INSERT INTO labyrinth_npc_unit_data VALUES (10,'a'),(20,'2025/12/31 12:00');
            CREATE TABLE unit_data(unit_id int,unit_name text);
            INSERT INTO unit_data VALUES (20,'新人');
        """)
        broken = self.root / "jp10067800.db"
        broken.write_bytes(b"invalid db")
        before = digest(jp)
        out = versions.jp_info(gd, self.root)
        self.assertEqual(out["version"], "10067700")
        self.assertEqual(out["unreadable"], ["10067800"])
        self.assertEqual(out["levels"], [1,2,5])
        self.assertEqual(out["last_npcs"], out["additional_npcs"])
        self.assertEqual((out["units_date"], out["gacha_date"]), ("",""))
        self.assertEqual(versions._dated("2026-02-09 12:00"), "2026/02/09")
        self.assertFalse(versions._dated("2026/02/29"))
        self.assertEqual(out["additional_quest_ids"], 1)
        self.assertEqual(out["additional_npcs"], [{"id":20,"name":"新人","start":"2025/12/31"}])
        self.assertEqual((gd.npc, gd.quests), ({10:1}, {1:True}))
        self.assertEqual(digest(jp), before)
