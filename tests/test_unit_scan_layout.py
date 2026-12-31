"""国服角色强化页布局、专武满级提示与续扫。只用合成画面和离线读字结果。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.account import scan, scanread


def word(text, x, y):
    return text, (x, y, 60, 25), .99


CAP = word("强化Lv上限 370", 1063, 155)
BIG = word("等级MAX", 884, 298)
SMALL = word("等级 max", 197, 174)
FULL = word("此专用装备1已强化至强化等级上限。", 750, 505)


class RankTests(unittest.TestCase):
    def test_both_locations(self):
        for box, love, pos in [(scan.RANK_BOX, scan.LOVE_BOX, 434), (scan.RANK_BOX_OLD, scan.LOVE_BOX_OLD, 548)]:
            x, y, w, h = box
            img = np.zeros((720, 1280, 3), np.uint8)
            img[y:y+h, x:x+w] = (90, 100, 255)
            for picture in [img, cv2.resize(img, (1920, 1080))]:
                with patch.object(scan, "read_number", side_effect=[39, 8]) as read:
                    self.assertEqual(scan.read_rank_love(picture), (39, 8))
                    self.assertEqual(read.call_args_list, [call(picture, box, "rank"), call(picture, love, "love")])
            row = [word("好感度", 161, 518), word("12", 333, 519),
                   word("品级", 370, 520), word("39", pos, 522)]
            self.assertEqual(scanread.header(row)["rank"], 39)
            self.assertEqual(scanread.header(row)["love"], 12)

    def test_missing_label_is_not_a_rank(self):
        with patch.object(scan, "read_number", return_value=8):
            self.assertEqual(scan.read_rank_love(np.zeros((720, 1280, 3), np.uint8)), (None, 8))
        self.assertIsNone(scanread.header([word("39", 434, 522)])["rank"])

    def test_love_region_ends_before_rank_text(self):
        x, _, width, _ = scan.LOVE_BOX
        self.assertGreaterEqual(x, 330)  # 多裁进左边的点线时，单独一个「1」会被重复读成「11」
        self.assertLessEqual(x, 333)
        self.assertGreaterEqual(x + width, 361)
        self.assertLess(x + width, 368)


class UniqueEquipTests(unittest.TestCase):
    def test_full_level_reads_current_cap(self):
        for labels in [[SMALL, BIG], [FULL, BIG], [FULL, SMALL], [FULL, word("等级MA>", 884, 298)]]:
            self.assertEqual(scanread.ue_tab([CAP, *labels])["level"], 370)
        self.assertEqual(scanread.ue_tab([word("强化LV上限 380", 1064, 157), FULL])["level"], 380)

    def test_no_level_from_unconfirmed_or_conflicting_cap(self):
        for items in [[CAP], [CAP, BIG], [CAP, SMALL], [FULL, BIG], [CAP, word("等级MA>", 884, 298)],
                      [CAP, BIG, word("此专用装备2已强化至强化等级上限。", 750, 505)],
                      [CAP, FULL, word("强化Lv上限 360", 1064, 157)],
                      [word("强化Lv上限 370", 1064, 380), BIG, SMALL],
                      [word("强化Lv上限 999", 1064, 157), FULL]]:
            with self.subTest(items=items):
                self.assertIsNone(scanread.ue_tab(items)["level"])

    def test_numeric_level_and_conflict(self):
        level = word("等级207", 885, 297)
        self.assertEqual(scanread.ue_tab([CAP, level, FULL])["level"], 207)
        conflict = scanread.ue_tab([CAP, level, FULL, word("等级355", 197, 174)])
        self.assertIsNone(conflict["level"])

    def test_absent_and_unworn(self):
        for extra in [[word("此专用装备1预定今后登场。", 750, 505)],
                      [word("获取方法", 690, 568), word("装备", 1040, 569)]]:
            got = scanread.ue_tab([CAP, *extra])
            self.assertTrue(got["none"])
            self.assertIsNone(got["level"])
        grey = np.zeros((720, 1280, 3), np.uint8)
        self.assertTrue(scanread.ue_tab([CAP], grey)["grey"])

    def test_max_label_locates_two_icons(self):
        with patch.object(scanread, "ue_layout", return_value=None), patch.object(scanread, "_slot_stars", return_value=5):
            self.assertEqual(scanread.ue2_level(None, [SMALL]), 5)
            self.assertIsNone(scanread.ue2_level(None, [word("等级MAX", 295, 176)]))


class FastScanTests(unittest.TestCase):
    def setUp(self):
        self.units = {1: scan.Unit(1, "甲", ue1=True), 2: scan.Unit(2, "乙", ue1=True)}
        self.saved = dict(level=374, rank=39, love=8, rarity=5, ue1=370,
                          skills={k: 374 for k in scan.SKILL_KEYS}, equip=[None, 5, None, 5, 5, 5])

    def scanner(self, **kwargs):
        return scan.Scan(Mock(), Mock(), Mock(), Mock(), Mock(), Mock(), self.units, full=True, fast=True, **kwargs)

    def test_reuse_equipment_only_within_rank(self):
        s = self.scanner()
        s.pages = Mock()
        s._samples = Mock()
        s.pages.unit.side_effect = [{"equip": self.saved["equip"]}, {}, {"equip": [None] * 6}]
        persons = [scan.Seen(1, rank=39), scan.Seen(2, rank=39), scan.Seen(2, rank=38)]
        for p in persons:
            s._details(p, p.uid, "头像")
        self.assertEqual(s.pages.unit.call_args_list,
                         [call(fast=True, equip=True), call(fast=True, equip=False), call(fast=True, equip=True)])
        self.assertEqual(persons[1].equip, self.saved["equip"])
        self.assertNotEqual(persons[2].equip, self.saved["equip"])

    def test_incomplete_progress_is_not_joined(self):
        walk = dict(first=1, order=[1, 2], at=2)
        for field in ("rank", "ue1", "level", "love", "equip", "skills", "rarity"):
            s = self.scanner(resume=walk, cache={1: {**self.saved, field: None}})
            s._at(2)
            self.assertFalse(s.arc, field)
            self.assertEqual(s.walked, dict(first=2, order=[], at=2))
        s = self.scanner(resume=walk, cache={1: self.saved})
        s._at(2)
        self.assertTrue(s.arc)
        self.assertEqual(s.walked["order"], [1])
        s._join_arc()
        self.assertEqual(s.out.seen[0].ue1, 370)

    def test_zero_is_not_an_unread_weapon(self):
        unit = scan.Unit(137601, "可可萝（向导幼君）")
        self.assertTrue(scan.read_whole(dict(self.saved, ue1=0, love=0), unit))
        self.assertFalse(scan.read_whole(dict(self.saved, ue1=None), unit))

    @patch.object(scan, "read_number", return_value=374)
    @patch.object(scan, "read_rank_love")
    def test_repeated_misses_halt_but_unreleased_weapon_does_not(self, header, _number):
        for rank, ue, released, message in [(None, 370, True, "品级"), (39, None, True, "专武"),
                                             (39, None, False, None)]:
            s = self.scanner()
            self.units[1].ue1 = released
            s.faces.identify.return_value = (1, 1.)
            header.return_value = rank, 8
            s.pages.unit = Mock(return_value={"ue": {"level": ue, "none": False}})
            s._samples = Mock()
            icon = {"fp": object(), "role": None, "attr": None}
            for _ in range(scan.UNREAD_RUN - 1):
                s._note(None, "", icon, 0)
            if message:
                with self.assertRaisesRegex(scan.Halt, message):
                    s._note(None, "", icon, 0)
            else:
                s._note(None, "", icon, 0)


if __name__ == "__main__":
    unittest.main()
