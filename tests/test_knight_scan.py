"""公主骑士强化读页、详情对账及缺项保留。使用合成 OCR 和精简节点表。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from longniang_pcr.account import convert, knight, scanpages, scanread as R
from longniang_pcr.account.store import Account


def item(t, x, y):
    return (t, (x, y, 84, 25), .99)


TITLE = item("公主骑士强化", 67, 6)
MASTER = [TITLE, item("强化数:114/126", 963, 166), item("强化详情", 142, 506)]
TREE = [TITLE, item("大师技能", 870, 82), item("6/6", 443, 573), item("5/5", 682, 322)]
DIALOG = [item("强化详情", 578, 36), item("关闭", 602, 617)] + [
    item(el, 390 + 122 * i, 110) for i, el in enumerate(R.KNIGHT_ELEMENTS)]


def frame(items):
    return None, None, items


class KnightPages(unittest.TestCase):
    def test_page_progress_is_not_a_tree_node(self):
        self.assertEqual(R.knight_page(MASTER), "master")
        self.assertEqual(R.master_progress(MASTER), (114, 126))
        self.assertEqual(R.knight_page([TITLE, item("114/126", 963, 166)]), "master")
        self.assertEqual(R.knight_page(TREE), "tree")
        self.assertEqual(R.knight_tree(TREE), dict(page=6, pages=6, full=True))
        self.assertIsNone(R.knight_tree(TREE[:-1]))
        self.assertEqual(R.knight_page([TITLE, item("1000/1000", 425, 258)]), "level")
        self.assertEqual(R.knight_page([TITLE, item("批量强化", 515, 565)]), "role")

    def test_only_valid_master_counter(self):
        self.assertEqual(R.master_progress([item("强化数：0 ／ 126", 952, 167)]), (0, 126))
        for items in (TREE, [item("强化数:114/126", 300, 500)], [item("强化数:127/126", 963, 166)],
                      [item("强化数:0/0", 963, 166)], [*MASTER, item("强化数:111/126", 973, 166)]):
            self.assertIsNone(R.master_progress(items))

    def test_never_tap_upgrade_when_detail_button_is_missing(self):
        p = scanpages.Pages(Mock(), Mock(), Mock(), Mock(), Mock())
        view = frame([TITLE, item("一键强化", 142, 506)])
        p.look = Mock(return_value=view)
        p._details(view, {})
        p.tap.assert_not_called()
        p.swipe.assert_not_called()

    def test_read_both_halves_and_close_dialog(self):
        p = scanpages.Pages(Mock(), Mock(), Mock(), Mock(), Mock())
        shared = [item("物理防御力", 362, 288), item("31.4%提升", 805, 288),
                  item("魔法防御力", 362, 325), item("31.4%提升", 805, 325)]
        low = [*DIALOG, *shared, item("物理造成伤害", 360, 473), item("17%提升", 824, 472),
               item("魔法造成伤害", 360, 510), item("18%提升", 823, 506),
               item("属性加成", 360, 545), item("74%提升", 819, 544)]
        views = [frame(MASTER)]
        for el in R.KNIGHT_ELEMENTS:
            views.extend([frame([*DIALOG, *shared, item(el + "属性的强化详情", 367, 177)]), frame(low)])
        p.look = Mock(side_effect=[*views, frame(MASTER)])
        master = p._goto("master", frame(TREE), "大师技能", y1=118)
        details = {}
        result = p._details(master, details)
        self.assertEqual(result, frame(MASTER))
        self.assertEqual(len(details), 5)
        self.assertEqual(p.swipe.call_count, 5)
        self.assertEqual(p.tap.call_count, 7)
        for d in details.values():
            self.assertEqual([d[k] for k in ("物理造成伤害", "魔法造成伤害", "属性加成")], [17, 18, 74])


class KnightFit(unittest.TestCase):
    def setUp(self):
        self.gd = SimpleNamespace(talent_nodes={1: (1, 5)}, talent_bonus={1: {1: {1: 4000}}},
                                  master_nodes={1: 1, 2: 1}, master_bonus=({1: {102: 1}}, {1: {104: 200}}))
        self.prev = Account(talent_nodes={1: 4}, master_nodes={1: 1})

    def apply(self, data):
        result = Account()
        convert.apply_knight(result, self.prev, self.gd, data)
        return result

    def test_tree_without_masters_keeps_previous(self):
        result = self.apply({"属性技能树": dict(page=1, pages=1, labels=5, partial=0)})
        self.assertEqual(result.master_nodes, self.prev.master_nodes)
        self.assertEqual(result.talent_nodes, {1: 5})

    def test_empty_tree_and_valid_master_count_are_independent(self):
        result = self.apply({"属性技能树": dict(page=1, pages=1, labels=0, partial=0), "大师技能进度": [2, 2]})
        self.assertEqual(result.talent_nodes, self.prev.talent_nodes)
        self.assertEqual(result.master_nodes, {1: 1, 2: 1})
        self.assertEqual(self.apply({"大师技能个数": 0}).master_nodes, {})
        self.assertEqual(self.apply({"大师技能个数": 2}).master_nodes, {1: 1, 2: 1})

    def test_conflict_or_wrong_total_needs_evidence(self):
        for data in [{"大师技能进度": (2, 3)}, {"大师技能进度": (2, 2), "大师技能个数": 0},
                     {"强化详情": {"火": {"HP": 40}}}]:
            self.assertEqual(self.apply(data).master_nodes, self.prev.master_nodes)

    def test_lower_detail_rows_disambiguate_count(self):
        data = {"大师技能进度": (2, 2), "大师技能个数": 1,
                "强化详情": {"火": {"HP": 40, "物理造成伤害": 1, "属性加成": 2}}}
        got = knight.fit(self.gd, data)
        self.assertTrue(got.exact)
        self.assertEqual((got.pages, got.masters), (1, 2))


if __name__ == "__main__":
    unittest.main()
