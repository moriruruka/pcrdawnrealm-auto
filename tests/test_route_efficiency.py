"""校验国服快捷路线、停稳和重开保护。全程不连接模拟器。"""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest import TestCase, main
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from longniang_pcr.maze import map as world, survey
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import AreaMap, Route
from longniang_pcr.maze.state import INSIDE, RunState
from longniang_pcr.sim import maze_rules
from test_score_shop import ctx_at


def make():
    r = Mock(step_mode=False)
    r.dev = Obj(target=Obj(kind="bluestacks"), grabber=Obj(name="ADB 原始（本机直读）"))
    options = RunOptions(marks1=True, shop2=True, ex4=True, spend=True, settle=51000, abort_early="on",
                         score_mode="steady", no_ticket_stop=True)
    config = {"maze": {"difficulty": 5, "gate_area4": 7500, "hard_restart_max": 4,
                       "hard_restart_areas": "1,2", "reroll_min_gain": 100}}
    sim = Obj(ready=True, verified_maze_version="202612302145", status=Obj(cn_version="202612302145"))
    ctx = Ctx(r, RunState(stage=INSIDE, guild="咲恋救济院", passes_before=1), options, config,
              judge=Obj(sim=sim), eyes=Mock(), came_from="map")
    ctx.eyes.hud.return_value = dict(chars=3, relics=2, coins=2000, chests=0)
    rc = [Obj(ly=416, x=640, label="normal", kind="normal")]
    ctx.eyes.map_view.return_value = Obj(area=1, reachable=rc, tiles=rc)
    r.look.return_value = Obj(page="map", img=object(), ms=185, res=Obj(hits={"map_retreat": 1}, busy=False))
    return ctx, r.look.return_value, rc


def first_map(good=True):
    m = AreaMap(1, complete=True)
    for c, kind in enumerate(("normal", "mark", "normal", "mark" if good else "event", "relic"), 1):
        m.set_tile(c, 416, kind, True)
        if c < 5:
            m.add_edges(c, {(416, 416): 1.0})
    return m


def fake_scan(m):
    def scan(sv, seen, *, decide):
        sv.skipped_home = decide(m, [416])
        return m
    return scan


class Verification(TestCase):
    def test_database_is_read_only_and_must_match(self):
        version = "202612302145"
        with TemporaryDirectory() as folder:
            p = Path(folder)
            file = p / ("prod" + version + ".db")
            for invalid in (version, "0", "123456789012a", "", None):
                self.assertFalse(maze_rules.verified(p, invalid))
            self.assertFalse(file.exists())
            with closing(sqlite3.connect(file)) as c:
                c.executescript("""
                    CREATE TABLE labyrinth_difficulty_data (difficulty,score_rate,map_group_id);
                    INSERT INTO labyrinth_difficulty_data VALUES(5,200,5);
                    CREATE TABLE labyrinth_map_bg_data (area_id,"column");
                    CREATE TABLE labyrinth_setting (setting_id,value);
                """)
                self.assertFalse(maze_rules.verified(p, version))
                c.executemany("INSERT INTO labyrinth_map_bg_data VALUES(?,?)", enumerate((6,7,7,8,8), 1))
                c.executemany("INSERT INTO labyrinth_setting VALUES(?,?)", maze_rules.EXPECTED.items())
                c.commit()
                before = file.read_bytes()
                self.assertTrue(maze_rules.verified(p, version))
                self.assertEqual(file.read_bytes(), before)
                for sql, undo in (
                    ("UPDATE labyrinth_difficulty_data SET score_rate=210",
                     "UPDATE labyrinth_difficulty_data SET score_rate=200"),
                    ("UPDATE labyrinth_map_bg_data SET [column]=8 WHERE area_id=1",
                     "UPDATE labyrinth_map_bg_data SET [column]=6 WHERE area_id=1"),
                    ("UPDATE labyrinth_setting SET value=590 WHERE setting_id=102",
                     "UPDATE labyrinth_setting SET value=600 WHERE setting_id=102"),
                    ("DROP TABLE labyrinth_setting", None),
                ):
                    c.execute(sql)
                    c.commit()
                    self.assertFalse(maze_rules.verified(p, version))
                    if undo:
                        c.execute(undo)
                        c.commit()

    def test_bound_to_current_sim_and_auto_first_column(self):
        ctx, _, _ = make()
        self.assertTrue(world._known_rules(ctx))
        ctx.judge.sim.status.cn_version = "different"
        self.assertFalse(world._known_rules(ctx))
        ctx.judge.sim.status = None
        self.assertFalse(world._known_rules(ctx))
        self.assertIsNone(survey.Survey(ctx.r, 1).expected)
        self.assertFalse(survey.Survey(ctx.r, 1).endpoints)
        self.assertTrue(survey.Survey(ctx.r, 1, known_rules=True).endpoints)
        self.assertFalse(survey.Survey(ctx.r, 1, mid=True, known_rules=True).endpoints)
        ctx.r.dev.grabber.name = "蓝叠窗口截图"
        self.assertFalse(survey.Survey(ctx.r, 1, known_rules=True).endpoints)
        ctx.r.step_mode = True
        self.assertIsNone(survey.Survey(ctx.r, 1, known_rules=True).expected)

    def test_right_edge_shortcut_needs_clear_links_all_incoming(self):
        ctx, _, _ = make()
        sv = survey.Survey(ctx.r, 1, known_rules=True)
        sv.map = first_map()
        self.assertFalse(sv._verified_end(5, 1188))
        for y in (240, 592):
            sv.map.set_tile(4, y, "event", True)
            sv.map.add_edges(4, {(y, 416): .88})
        self.assertTrue(sv._verified_end(5, 1188))
        self.assertFalse(sv._verified_end(5, 1201))
        sv.map.edges[4][(416, 416)] = .87
        self.assertFalse(sv._verified_end(5, 1188))
        sv.map.edges[4][(416, 416)] = .99
        sv.map.set_tile(5, 416, "mark", True)
        self.assertFalse(sv._verified_end(5, 1188))


class Alignment(TestCase):
    def setUp(self):
        self.ctx, self.seen, self.rc = make()
        self.sv = survey.Survey(self.ctx.r, 1, known_rules=True)
        self.sv.home_x = 640

    def test_first_drag_from_gap_within_touch_bounds(self):
        self.ctx.r.human.rng.uniform.side_effect = lambda lo, hi: (lo + hi) / 2
        for d in (852, 690):
            self.assertTrue(1129 <= self.sv._start_x(d) <= 1190)
        for offset in (0, 690, 849, 1390, 1732, 2090):
            self.sv.offset = offset
            for d in (690, 880, -852, -1060):
                x = self.sv._start_x(d)
                self.assertTrue(90 <= x <= 1190 and 90 <= x-d <= 1190)

    @patch.object(survey.TL, "find_tiles", return_value=[])
    @patch.object(survey.TL, "reachable")
    @patch.object(survey.TL, "area_number", return_value=1)
    def test_real_window_empty_first_drag_retries_once_without_deciding_on_two_columns(self, area, glow, _):
        for outcome in ("recovered", "stalled", "dialog", "other_area"):
            ctx, seen, rc = make()
            ctx.r.dev.grabber.name = "蓝叠窗口截图"
            ctx.r.look_alt.return_value = Obj(page="dlg_move") if outcome == "dialog" else seen
            area.return_value = 2 if outcome == "other_area" else 1
            sv = survey.Survey(ctx.r, 1, known_rules=True)
            glow.return_value = rc
            sv._drag = Mock(side_effect=[(seen, 0), (seen, 690 if outcome == "recovered" else 0)])
            def absorb(img):
                if sv.offset:
                    sv.map = first_map(False)
                else:
                    sv.map.set_tile(2, 416, "event", True)
                return 990, 2
            sv._absorb = absorb
            decide = Mock(return_value=True)
            if outcome == "recovered":
                result = sv.run(seen, decide=decide)
                self.assertEqual(result.last, 5)
                decide.assert_called_once_with(result, [416])
            elif outcome == "stalled":
                with self.assertRaisesRegex(survey.Halt, "已重扫一次"):
                    sv.run(seen, decide=decide)
                decide.assert_not_called()
            else:
                self.assertIsNone(sv.run(seen, decide=decide))
                decide.assert_not_called()
            wants = [x.args[1] for x in sv._drag.call_args_list]
            self.assertEqual(wants, [852, 690] if outcome in ("recovered", "stalled") else [852])

    def test_return_stall_finds_glow_instead_of_choosing_offscreen(self):
        self.sv.offset = 849
        self.sv._drag = Mock(return_value=(self.seen, 0))
        with patch.object(survey.TL, "find_tiles", return_value=[]), patch.object(survey.TL, "reachable", return_value=self.rc):
            self.assertEqual(self.sv._return_home(self.seen), (self.seen, 1))
        self.assertEqual(self.sv.offset, 0)

    @patch.object(survey.TL, "area_number", return_value=1)
    @patch.object(survey.TL, "find_tiles", return_value=[])
    @patch.object(survey.TL, "reachable", return_value=[])
    def test_window_delayed_two_adb_frames_or_rescan(self, *_):
        sv, r = self.sv, self.ctx.r
        r.look_alt.return_value = self.seen
        r.dev.grabber.name = "蓝叠窗口截图"
        sv.endpoints = False
        sv._realign = Mock(side_effect=[852, 852, 852])
        self.assertEqual(sv._delayed_drag(852, self.seen), (self.seen, 852))
        self.assertEqual(r.look_alt.call_count, 2)
        r.verify_window.assert_not_called()
        sv._realign.side_effect = [852, 840]
        self.assertEqual(sv._delayed_drag(852, self.seen)[1], 0)
        r.verify_window.assert_called_once()
        sv._realign.side_effect = [852, 853, survey.Halt("仍是旧帧")]
        r.verify_window.return_value = True
        self.assertEqual(sv._delayed_drag(852, self.seen)[1], 853)
        self.assertTrue(sv.endpoints)

    @patch.object(survey.TL, "find_tiles", return_value=[])
    def test_requires_two_stationary_reads_and_rejects_unexpected_phase(self, tiles):
        sv, r = self.sv, self.ctx.r
        sv._realign = Mock(side_effect=[689, 700, 700])
        self.assertEqual(sv._endpoint(700)[1], 700)
        self.assertEqual(r.look.call_count, 3)
        sv._realign = Mock(return_value=350)
        with self.assertRaises(survey._UncertainDrag):
            sv._endpoint(700)
        sv.offset = 1040  # 右边界把本次拖动截短，末列回到 650 附近。
        self.assertEqual(sv._endpoint(700)[1], 350)
        self.seen.page = "loading"
        self.assertIsNone(sv._endpoint(700))

    @patch.object(survey.TL, "find_tiles", return_value=[])
    def test_no_grid_cannot_trigger_a_decision(self, _):
        sv = self.sv
        with self.assertRaises(survey.Halt):
            sv._realign(self.seen.img, 690, 690, endpoint=True)
        sv._realign = Mock(side_effect=survey.Halt("有两个对齐位置"))
        with self.assertRaises(survey._UncertainDrag):
            sv._endpoint(700)

    @patch.object(survey.TL, "find_tiles", return_value=[])
    @patch.object(survey.TL, "reachable")
    def test_ambiguous_drag_rescans_before_deciding(self, glow, _):
        sv = self.sv
        glow.return_value = self.rc
        sv._home_by_glow = Mock(return_value=self.seen)
        sv._drag = Mock(side_effect=[survey._UncertainDrag("位置不唯一"), (self.seen, 690)])
        sv._return_home = Mock(side_effect=AssertionError)
        def absorb(img):
            if not sv.conservative:
                sv.map.set_tile(1, 416, "event", True)
            elif sv.offset:
                sv.map = first_map(False)
            else:
                self.assertFalse(sv.map.rows)
            return 990, 2
        sv._absorb = absorb
        decide = Mock(return_value=True)
        result = sv.run(self.seen, decide=decide)
        self.assertFalse(sv.endpoints)
        self.assertTrue(sv.conservative and sv.skipped_home)
        self.assertEqual(result.kind(1, 416), "normal")
        sv._home_by_glow.assert_called_once()
        decide.assert_called_once_with(result, [416])

    @patch.object(survey.TL, "find_tiles", return_value=[])
    @patch.object(survey.TL, "reachable")
    def test_incomplete_map_or_wrong_length_has_no_callback(self, glow, _):
        sv = self.sv
        glow.return_value = self.rc
        sv._absorb = Mock(return_value=(755, 4))
        sv._home_by_glow = Mock(return_value=None)
        sv.map = first_map()
        sv.map.last = 4
        decision = Mock()
        self.assertIsNone(sv.run(self.seen, decide=decision))
        decision.assert_not_called()
        sv.map.last = 5
        del sv.map.edges[2]
        self.assertIsNone(sv.run(self.seen, decide=decision))
        decision.assert_not_called()


class Rerolls(TestCase):
    def test_hard_reject_before_scout_and_status_but_keeps_ticket_check(self):
        for passes in (0, 1):
            ctx, seen, rc = make()
            ctx.state.passes_before = passes
            with (patch.object(survey.Survey, "run", autospec=True, side_effect=fake_scan(first_map(False))) as scan,
                  patch.object(world, "_scout") as scout,
                  patch.object(world.status, "open_from_map") as opened):
                world.on_map(ctx, seen)
                self.assertTrue(ctx.state.retreat)
                self.assertEqual(ctx.state.restart, bool(passes))
                self.assertEqual(ctx.state.stop_all, not passes)
                self.assertEqual(scan.call_count, passes)
                opened.assert_not_called()
                scout.assert_not_called()
                if passes:
                    self.assertEqual(ctx.services["survey_refund"], (1, 0))
                    self.assertEqual(ctx.services["hard_restarts"], 1)
                    ctx.eyes.map_view.return_value.reachable = []
                    with patch.object(world, "tap_key") as tap:
                        world.on_map(ctx, seen)
                        self.assertEqual(tap.call_args.args[2], "map.retreat")
                    self.assertFalse(ctx.state.ended)

    def test_allowed_or_capped_map_still_reads_status_then_scouts(self):
        for good in (True, False):
            ctx, seen, rc = make()
            ctx.services["hard_restarts"] = 0 if good else 4
            with (patch.object(survey.Survey, "run", autospec=True, side_effect=fake_scan(first_map(good))) as scan,
                  patch.object(world, "_scout", return_value=True) as scout,
                  patch.object(world.status, "open_from_map") as opened):
                world.on_map(ctx, seen)
                self.assertFalse(ctx.state.retreat)
                self.assertNotIn("survey_refund", ctx.services)
                world.on_map(ctx, seen)
                opened.assert_called_once()
                ctx.state.relics = [1, 2]
                world.on_map(ctx, seen)
                scout.assert_called_once()
                scan.assert_called_once()

    def test_busy_changed_or_missing_anchor_does_not_fast_tap(self):
        for reason in ("busy", "missing", "other", "moves", "not_map"):
            ctx, seen, _ = make()
            ctx.state.want_retreat("test", restart=True)
            ctx.services["survey_refund"] = (1, 0)
            ctx.eyes.map_view.return_value.reachable = []
            if reason == "busy":
                seen.res.busy = True
            if reason == "missing":
                seen.res.hits.clear()
            if reason == "other":
                ctx.eyes.map_view.return_value.area = 2
            if reason == "moves":
                ctx.state.moves.append("event")
            if reason == "not_map":
                ctx.came_from = "dlg_move"
            with patch.object(world, "tap_key") as tap:
                world.on_map(ctx, seen)
                tap.assert_not_called()
                ctx.r.wait_leave.assert_called_once()

    def test_only_checked_area_four_can_use_the_configured_gate(self):
        for kind in ("unknown", "unsure", "dead", "exact", "fail", "observe"):
            ctx, _, _ = make()
            ctx.state.area = 4
            route = Route([], value=7500 if kind == "exact" else 6083, unsure=kind == "unsure",
                          dead_end=kind == "dead", kinds=[None if kind == "unknown" else "extreme"])
            if kind == "observe":
                ctx.opts.abort_early = "observe"
            world._gate_layout(ctx, route)
            self.assertEqual(ctx.state.retreat, kind == "fail")
            self.assertEqual(ctx.state.aborted, kind == "fail")


class FinalScore(TestCase):
    def test_twice_at_line_accepts_below_restarts_and_unconfirmed_holds(self):
        for how in ("exact", "below", "busy", "changed", "no_read", "wrong_count", "transient"):
            # 路线有 6 普通、6 极难。52 人 + 26 件算 51,200，51 人为刚好 51,000。
            chars = 50 if how == "below" else 51
            ctx = ctx_at(6, chars, 26, 0)
            ctx.eyes = Mock()
            good = dict(chars=chars, relics=26, coins=20)
            ctx.services["score_observed"] = (chars, 26, 0)
            seen = Obj(page="map", img=object(), res=Obj(busy=False))
            ctx.r.look.return_value = Obj(page="loading" if how == "changed" else "map", img=object(),
                                          res=Obj(busy=how == "busy"))
            ctx.eyes.hud.return_value = {} if how == "no_read" else good
            if how == "wrong_count":
                ctx.state.roster.pop()
            if how == "transient":
                ctx.eyes.hud.side_effect = [{}, good, good]
            result = world._final_gate(ctx, seen)
            if how in ("exact", "transient"):
                self.assertIsNone(result)
                self.assertEqual(ctx.state.final_score, 51000)
                self.assertEqual(ctx.state.settled, "fight")
            elif how == "below":
                self.assertTrue(ctx.state.retreat)
                self.assertEqual(ctx.state.final_score, 50800)
            else:
                self.assertTrue(result.hold, how)
                self.assertFalse(ctx.state.retreat)
                self.assertEqual(ctx.state.settled, "hold")


if __name__ == "__main__":
    main()
