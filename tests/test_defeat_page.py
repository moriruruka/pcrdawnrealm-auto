"""失败页的三种按钮布局，仅用识别模板拼出离线测试画面。"""
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from longniang_pcr.maze.eyes import Eyes
from longniang_pcr.ops.vision.pages import PageBook


class DefeatPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = PageBook(SRC / "assets/pages")
        cls.eyes = Eyes(cls.book, None, None, {})

    def frame(self, layout, boss=False, omit=None):
        img = np.full((720, 1280, 3), 110, dtype=np.uint8)

        def stamp(key, x, y):
            if key != omit:
                tpl = self.book.tmpl[key]
                h, w = tpl.shape
                img[y:y+h, x:x+w] = tpl[:, :, None]

        if boss:
            stamp("defeat_title_boss", 466, 44)
        else:
            stamp("defeat_title", 486, 38)
        y = 660 if boss else 642
        if layout == "next":
            stamp("next_text", 1038, y)
        else:
            stamp("defeat_retry", 1020, y)
            stamp("defeat_end", 572 if layout == "three" else 735, y)
            if layout == "three":
                stamp("defeat_skip", 808, y)
        return img

    def test_three_buttons(self):
        for boss in (False, True):
            for size in ((1280, 720), (1920, 1080)):
                with self.subTest(boss=boss, size=size):
                    img = cv2.resize(self.frame("three", boss), size)
                    result = self.book.recognize(img)
                    self.assertEqual(result.page, "defeat")
                    self.assertEqual(set(result.hits), {
                        "defeat_title_boss" if boss else "defeat_title",
                        "defeat_end", "defeat_skip", "defeat_retry",
                    })
                    for key, left, right in (("end", 501, 713), ("retry", 975, 1182)):
                        x, y, w, h = self.eyes.defeat_box(img, key)
                        self.assertGreaterEqual(x, left)
                        self.assertLessEqual(x + w, right)
                        self.assertAlmostEqual(y + h / 2, 676 if boss else 658, delta=2)
                    self.assertIsNone(self.eyes.defeat_box(img, "skip"))

    def test_three_buttons_require_all_labels_and_title(self):
        for key in ("defeat_end", "defeat_skip", "defeat_retry", "defeat_title"):
            with self.subTest(key=key):
                img = self.frame("three", omit=key)
                self.assertNotEqual(self.book.recognize(img).page, "defeat")
        self.assertNotEqual(self.book.recognize(self.frame("three") // 2).page, "defeat")

    def test_old_buttons_and_waiver(self):
        for boss in (False, True):
            with self.subTest(boss=boss):
                img = self.frame("two", boss)
                result = self.book.recognize(img)
                self.assertEqual(result.page, "defeat")
                self.assertEqual(set(result.hits), {"defeat_retry", "defeat_end"})
                for key, center in (("end", 770), ("retry", 1075)):
                    x, y, w, h = self.eyes.defeat_box(img, key)
                    self.assertAlmostEqual(x + w / 2, center, delta=2)
                    self.assertAlmostEqual(y + h / 2, 674 if boss else 656, delta=2)
                self.assertEqual(self.book.recognize(self.frame("next", boss)).page, "defeat_next")


if __name__ == "__main__":
    unittest.main()
