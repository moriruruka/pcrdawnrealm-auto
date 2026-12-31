"""修复后回收首战前中断的一局。只接受最近一次明确停下的迷宫记录，不出发、不结算。"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longniang_pcr import config, paths
from longniang_pcr.maze.common import tap_key
from longniang_pcr.maze.eyes import Eyes
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import RunState
from longniang_pcr.ops.device.device import Device, DeviceError
from longniang_pcr.ops.hands import Hands
from longniang_pcr.ops.human import Human, HumanParams
from longniang_pcr.ops.runner import Halt, Limits, Runner
from longniang_pcr.ops.stop import HotkeyWatcher, StopFlag, Stopped
from longniang_pcr.ops.vision.pages import PageBook
from longniang_pcr.ui import console
from longniang_pcr.ui.active_maze import ActiveMaze
from longniang_pcr.ui.runlog import RunLog


def previous(events: list[dict]) -> tuple[dict, int, int]:
    def records(kind):
        return [e for e in events if e.get("kind") == kind]

    if (len(records("device")) != 1 or len(records("passes")) != 1
            or not records("stopped") or records("lap_end") or records("takeover")
            or records("battle_start") or records("battle_end") or records("team_plan")
            or [m.get("tile") for m in records("move_type")] != ["normal"]
            or not records("hud") or not records("plan")):
        raise Halt("最近一局无法核实为首次移动后、普通战开战前中断。")
    hud = records("hud")[-1]
    plan = records("plan")[-1]
    path = plan.get("path")
    if (tuple(hud.get(k) for k in ("moves", "chars", "relics", "chests", "coins")) != (0, 3, 2, 0, 2000)
            or plan.get("area") != 1 or not path or len(path[0]) != 2 or path[0][0] != 1
            or type(path[0][1]) is not int or plan.get("kinds", [])[:1] != ["normal"]):
        raise Halt("首格路线或出发时的资源无法核实。")
    count = records("passes")[0].get("n")
    if type(count) is not int or not 1 <= count <= 99:
        raise Halt("无法核实原有通行证数量。")
    return records("device")[0], count, path[0][1]


def refund(ctx: Ctx, count: int, first_row: int) -> None:
    def observe(*pages):
        seen = ctx.r.observe()
        ctx.log.shot(seen.img, "check_" + seen.page, png=True)
        if seen.page not in pages:
            raise Halt(f"预期 {'或'.join(pages)}，实际为 {seen.page}，不继续。")
        return seen

    def choose(seen, key, label):
        if tap_key(ctx, seen, key, label) != "tapped":
            raise Halt(f"「{label}」未确认，停止。")

    current = observe("battle_ready", "map")
    if current.page == "battle_ready":
        if ctx.eyes.ready_kind(current.img) != "normal":
            raise Halt("没有确认普通战，停止。")
        choose(current, "ready.map", "查看地图")
        current = observe("map")
    hud = ctx.eyes.hud(current.img)
    view = ctx.eyes.map_view(current.img)
    tiles = view.reachable
    ctx.log.event("refund_map", area=view.area, hud=hud, tiles=[[t.x, t.ly, t.label] for t in tiles])
    # 战斗准备里的「查看地图」隐藏了金币和宝箱。旧记录必须完整，并核对当前唯一亮格和原计划。
    if (view.area != 1 or hud.get("chars") != 3 or hud.get("relics") != 2
            or (hud.get("chests"), hud.get("coins")) not in ((None, None), (0, 2000))
            or len(tiles) != 1 or tiles[0].label != "normal" or tiles[0].inferred
            or abs(tiles[0].x - 640) > 12 or abs(tiles[0].ly - first_row) > 12):
        raise Halt("地图与未开战的第一格不符，停止。")
    choose(current, "map.retreat", "撤退（无报酬）")
    dialog = observe("dlg_end")
    marks = ctx.eyes.end_dialog(dialog.img)
    ctx.log.event("refund_dialog", **marks)
    if marks != dict(refund=True, three=False, nopay=False):
        raise Halt("未明确识别「将返还迷宫通行证」，不点确认。")
    choose(dialog, "end.ok", "确认退还迷宫通行证")
    home = observe("lab_home")
    actual = ctx.eyes.passes(home.img)
    ctx.log.event("refund_check", expected=count, actual=actual)
    if actual != count:
        raise Halt(f"原有 {count} 张，现读到 {actual}，请手动核对。")
    ctx.log.say(f"已回迷宫首页，通行证核实为 {actual} 张。")


def main() -> int:
    console.setup()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refund-first", required=True, metavar="记录目录名")
    args = parser.parse_args()
    root = paths.PROJECT_ROOT
    if ActiveMaze.current(root) is not None:
        parser.error("迷宫任务仍在运行，不能执行退票。")
    latest = max((root / "logs/laps").glob("*_maze"), default=None)
    if not latest or latest.name != args.refund_first:
        parser.error("请指定最近一次迷宫记录的目录名。")
    log = RunLog("refund_first")
    try:
        events = [json.loads(s) for s in (latest / "events.jsonl").read_text("utf-8").splitlines()]
        device, count, first_row = previous(events)
        cfg = config.load()
        with ExitStack() as stack:
            stop = StopFlag()
            stack.callback(HotkeyWatcher(stop, cfg.get("stop_key", "F12")).start().close)
            dev = Device.open(log)
            stack.callback(dev.close)
            now = dev.describe()
            if not dev.can_touch or any(not device.get(k) or now.get(k) != device[k] for k in ("serial", "game")):
                raise Halt("当前设备或游戏与中断记录不符，停止。")
            book = PageBook(root / "assets/pages")
            eyes = Eyes(book, None, None, {})
            human = Human(dev, HumanParams.from_dict(cfg.get("human")), stop, idle=False)
            runner = Runner(dev, book, human, log, stop, step_mode=False, limits=Limits(max_taps=4, max_seconds=90))
            hands = Hands()
            if hands.start():
                stack.callback(hands.stop)
                runner.hands = hands
            refund(Ctx(runner, RunState(), RunOptions(), cfg, eyes=eyes), count, first_row)
        return 0
    except (Halt, DeviceError, Stopped, OSError, ValueError) as exc:
        log.say(f"已停止。{exc}")
        log.event("halt", why=str(exc))
        return 1
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())
