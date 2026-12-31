"""战斗准备的两种布局及中断后的退票保护。全部使用离线画面或替身。"""
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock
import sys
import unittest

import cv2
import numpy as np

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "tools"))
import refund_first
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.vision.pages import PageBook


class ReadyPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = PageBook(SRC / "assets/pages")

    def frame(self, fight, map_icon):
        image = np.full((720, 1280, 3), 110, dtype=np.uint8)

        def stamp(name, x, y):
            tpl = self.book.tmpl[name]
            h, w = tpl.shape
            image[y:y+h, x:x+w] = tpl[:, :, None]

        if fight:
            stamp("ready_fight", 1080 if fight == "new" else 1050, 592)
        if map_icon == "new":
            stamp("ready_map_round", 686, 580)
        elif map_icon:
            stamp("ready_map", 740, 592)
        return image

    def test_both_versions_and_sizes(self):
        for style in ("old", "new"):
            for size in ((1280, 720), (1920, 1080)):
                with self.subTest(style=style, size=size):
                    image = cv2.resize(self.frame(style, style), size)
                    result = self.book.recognize(image)
                    self.assertEqual(result.page, "battle_ready")
                    self.assertEqual(set(result.hits), {"ready_fight", "ready_map_round" if style == "new" else "ready_map"})

    def test_both_marks_from_same_version_required(self):
        for a in (None, "old", "new"):
            for b in (None, "old", "new"):
                if a and a == b:
                    continue
                with self.subTest(a=a, b=b):
                    self.assertNotEqual(self.book.recognize(self.frame(a, b)).page, "battle_ready")
        self.assertNotEqual(self.book.recognize(self.frame("new", "new") // 2).page, "battle_ready")

    def test_neither_touch_box_overlaps_skip(self):
        for name, left, right in (("ready.map", 688, 746), ("ready.fight", 1030, 1200)):
            x, y, w, h = BOX[name]
            self.assertGreaterEqual(x, left)
            self.assertLessEqual(x + w, right)
            self.assertGreaterEqual(y, 580)
            self.assertLessEqual(y + h, 640)


class FirstRefund(unittest.TestCase):
    def setUp(self):
        self.r = Mock()
        self.r.tap.return_value = "tapped"
        self.r.wait_leave.return_value = True
        self.pages = [Obj(page=name, img=name) for name in ("battle_ready", "map", "dlg_end", "lab_home")]
        self.r.observe.side_effect = self.pages
        self.ctx = Obj(r=self.r, eyes=Mock(), log=Mock())
        e = self.ctx.eyes
        e.ready_kind.return_value = "normal"
        e.hud.return_value = dict(chars=3, relics=2, chests=None, coins=None)
        e.map_view.return_value = Obj(area=1, reachable=[Obj(label="normal", ly=516, x=640, inferred=False)])
        e.end_dialog.return_value = dict(three=False, refund=True, nopay=False)
        e.passes.return_value = 2
        self.events = [
            dict(kind="device", serial="test"), dict(kind="passes", n=2),
            dict(kind="hud", moves=0, chars=3, relics=2, chests=0, coins=2000),
            dict(kind="plan", area=1, path=[[1, 516]], kinds=["normal"]),
            dict(kind="move_type", tile="normal"), dict(kind="stopped"),
        ]

    def test_previous_requires_unplayed_first_normal(self):
        self.assertEqual(refund_first.previous(self.events)[1:], (2, 516))
        for kind in ("battle_start", "battle_end", "team_plan", "takeover", "move_type", "lap_end"):
            with self.subTest(kind=kind), self.assertRaises(Halt):
                refund_first.previous(self.events + [dict(kind=kind, tile="normal")])
        with self.assertRaises(Halt):
            refund_first.previous(self.events[:-1])

    def test_only_refund_then_stop_on_home(self):
        refund_first.refund(self.ctx, 2, 516)
        self.assertEqual([c.args[1] for c in self.r.tap.call_args_list],
                         [BOX[k] for k in ("ready.map", "map.retreat", "end.ok")])
        self.ctx.eyes.passes.assert_called_once_with("lab_home")

    def test_other_tile_never_opens_retreat(self):
        self.r.observe.side_effect = self.pages[1:]
        with self.assertRaises(Halt):
            refund_first.refund(self.ctx, 2, 316)
        self.r.tap.assert_not_called()

    def test_no_confirm_for_ambiguous_or_no_reward_dialog(self):
        for refund, three, nopay in ((False, False, False), (False, False, True), (True, False, True), (True, True, False)):
            with self.subTest(flags=(refund, three, nopay)):
                self.r.tap.reset_mock()
                self.r.observe.side_effect = self.pages
                self.ctx.eyes.end_dialog.return_value = dict(refund=refund, three=three, nopay=nopay)
                with self.assertRaises(Halt):
                    refund_first.refund(self.ctx, 2, 516)
                self.assertEqual(self.r.tap.call_count, 2)

    def test_home_count_required(self):
        self.ctx.eyes.passes.return_value = 1
        with self.assertRaises(Halt):
            refund_first.refund(self.ctx, 2, 516)
        self.assertEqual(self.r.tap.call_count, 3)


if __name__ == "__main__":
    unittest.main()
