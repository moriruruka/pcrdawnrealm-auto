"""用旧版实战截图检查新地图操作和末店上界。只离线调用识别器和策略，不接受设备参数。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import random
from types import SimpleNamespace as Obj

import cv2
import numpy as np

import replay
import score_replay
from longniang_pcr.maze import map as maps, scoreplan
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import RunState
from longniang_pcr.maze.survey import Halt, Survey, TL
from longniang_pcr.ops.runner import Seen
from longniang_pcr.ops.vision.pages import PageBook
from longniang_pcr.sim.maze_rules import verified


def last(records, kind):
    return next((r for r in reversed(records) if r["kind"] == kind), {})


def events(path):
    return [json.loads(s) for s in (path / "events.jsonl").read_text("utf-8-sig").splitlines() if s.strip()]


def scans(folder, records):
    """旧日志的 swipe 截图在起拖前，最后一张在回原位后的下一次操作。"""
    start = 0
    for i, survey in enumerate(records):
        if survey["kind"] != "survey_done":
            continue
        block = records[start:i]
        start = i + 1
        first = next((k for k, x in enumerate(block) if x["kind"] == "survey_view"), len(block))
        block = block[first:]
        views = [x for x in block if x["kind"] == "survey_view"]
        moves = [x for x in block if x["kind"] == "swipe" and x["page"] == "map"]
        motions = [x for x in block if x["kind"] == "survey_drag"]
        after = next((x for x in records[start:] if x["kind"] in ("tap", "swipe") and x["page"] == "map"), {})
        pics = [folder / "shots" / Path(x.get("shot") or "").name for x in moves + [after]]
        if (len(views) < 2 or len(moves) != len(motions) or len(moves) != survey["drags"]
                or len(views) > len(moves) or survey.get("skipped_home") or not all(f.is_file() for f in pics)):
            yield survey, None, None, None
            continue
        frames = [cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), cv2.IMREAD_COLOR) for p in pics]
        if any(img is None or img.shape != (720, 1280, 3) for img in frames):
            yield survey, None, None, None
            continue
        yield survey, views, motions, frames


class Log:
    def __init__(self):
        self.records = []

    def say(self, *args, **kwargs):
        pass

    def event(self, kind, **kw):
        self.records.append(dict(kind=kind, **kw))


class Table:
    """从重叠的旧视野抽取识别器输入。静态平移只用于测试定位，不模拟真实拖动时间、惯性或加载。"""
    def __init__(self, book, views, frames, error=0):
        self.book = book
        self.log = Log()
        self.human = Obj(rng=random.Random(0))
        self.step_mode = False
        self.dev = Obj(target=Obj(kind="bluestacks"), grabber=Obj(name="ADB 原始"))
        if error == "window":
            self.dev.grabber.name = "蓝叠窗口截图"
            self.dev.screenshot = lambda: self.frame
        self.stop = Obj(sleep=lambda s: None, check=lambda: None)
        self.pause = lambda s: None
        self.error = error
        self.ops = []
        self.frames = frames
        self.origins = [v["offset"] for v in views]
        self.move(0)

    def move(self, dx, *, tick=False):
        shift = self.offset = max(0, min(self.origins[-1], round(dx)))
        near = min(range(len(self.origins)), key=lambda k: abs(self.origins[k] - shift))
        img = self.frames[near]
        if shift != self.origins[near]:
            # 仅平移地图区。各段在相邻视野中心的中点交接，不覆盖固定的页签、HUD 和撤退按钮。
            img = img.copy()
            start = 0
            for k, origin in enumerate(self.origins):
                right = 1280 if k == len(self.origins) - 1 else max(
                    0, min(1280, round((origin + self.origins[k+1]) / 2 + 640 - shift)))
                if right > start:
                    off = shift - origin
                    if start + off < 0 or right + off > 1280:
                        raise ValueError("相邻视野没有完整覆盖")
                    img[89:617, start:right] = self.frames[k][89:617, start+off:right+off]
                    lo, hi = max(start, 386), min(right, 797)
                    if lo < hi:
                        img[617:638, lo:hi] = self.frames[k][617:638, lo+off:hi+off]
                start = right
        self.frame = img
        if not tick:
            self.current = Seen(img, self.book.recognize(img), ms=150)

    def look(self):
        return self.current

    def swipe(self, seen, start, end, label, **kw):
        d = round(start[0] - end[0])
        self.ops.append(d)
        tick = kw.get("on_tick")
        if self.error == "window":
            # 从旧地图取每隔约 70 像素的中间画面，调用正式的相位跟踪器。不做速度推算。
            origin = self.offset
            if tick:
                steps = max(1, math.ceil(abs(d) / 70))
                for i in range(1, steps + 1):
                    self.move(origin + i * d / steps, tick=True)
                    tick()
            self.move(origin + d)
            return "tapped"
        if tick is not None:
            raise ValueError("需要逐帧重扫，静态回放无法验证")
        self.move(self.offset + d + (self.error if d > 0 else -self.error))
        return "tapped"


def alignments(table, grid, views, motions, frames):
    """在原始旧图上逐段独立验证定位，不将估计误差逐段累加。"""
    sv = Survey(table, grid.area)
    sv.home_x = views[0]["cols"][0][0]
    sv.x0 = sv.home_x - TL.COL_DX
    stats = Counter()
    for j, (motion, img) in enumerate(zip(motions, frames[1:], strict=True)):
        if j < len(views):
            sv.offset = views[j]["offset"]
            for _, c, rows in views[j]["cols"]:
                for ly in rows:
                    label = grid.kind(c, ly)
                    sv.map.set_tile(c, ly, label, label is not None)
        try:
            got = sv._realign(img, motion["want"], motion["want"], endpoint=True)
            stats["within_5px" if abs(got - motion["got"]) <= 5 else "wrong"] += 1
        except Halt:
            stats["refused"] += 1
        sv.offset += motion["got"]
    return stats


def signature(ctx):
    s, r = ctx.state, ctx.state.route
    return dict(redo=bool(s.restart and s.retreat), extreme=r.kinds.count("extreme"),
                ok=r.ok, path=[ly for _, ly in r.path], kinds=r.kinds, unsure=r.unsure, dead_end=r.dead_end)


def replay_map(records, survey, views, motions, frames, book, cfg, ver, used, errors):
    lap = last(records, "lap")
    area = survey["area"]
    before = last([v for v in records if v["t"] <= views[0]["t"]], "hud")

    def context(runner):
        s = RunState(area=area, lap=lap["trip"], guild=lap["guild"])
        s.hud.coins = before.get("coins")
        sim = Obj(ready=True, verified_maze_version=ver, status=Obj(cn_version=ver))
        return Ctx(runner, s, RunOptions.from_dict(lap["options"]), cfg,
                   judge=Obj(sim=sim), services={"hard_restarts": used})

    def baseline(table, grid, starts):
        ctx = context(table)
        ctx.state.area_map = grid
        if maps._accept(ctx, maps._plan(ctx, 1, starts), 1, starts):
            maps._gate_layout(ctx, ctx.state.route)
        return signature(ctx)

    table = Table(book, views, frames)
    grid = replay.area_map(survey)
    stats = alignments(table, grid, views, motions, frames)
    recorded = baseline(table, grid, survey["starts"])
    sv = Survey(table, area)
    sv.home_x = views[0]["cols"][0][0]
    sv.x0 = sv.home_x - TL.COL_DX
    for v, img in zip(views, frames):
        sv.offset = v["offset"]
        sv._absorb(img)
    rc = TL.reachable(TL.find_tiles(book, frames[0]))
    raw = baseline(table, sv.map, sorted(t.ly for t in rc))
    samples = {}
    for error in errors:
        rr = Table(book, views, frames, error)
        ctx = context(rr)
        try:
            maps._survey(ctx, rr.look(), rc)
            if ctx.state.area_map is None:
                raise ValueError("无法完整读图")
            result = signature(ctx)
            end = rr.look()
            refund_signal = ("survey_refund" in ctx.services and end.page == "map" and not end.res.busy
                             and "map_retreat" in end.res.hits and TL.area_number(book, end.img) == area)
            samples[str(error)] = dict(drags=len(rr.ops), skipped_home="survey_refund" in ctx.services,
                                       refund_signal=refund_signal,
                                       same_as_jpeg=result == raw, same_as_log=result == recorded,
                                       same_redo=result["redo"] == recorded["redo"],
                                       same_extreme=result["extreme"] == recorded["extreme"],
                                       moves=rr.ops, result=result)
        except (Halt, ValueError) as exc:
            samples[str(error)] = dict(error=str(exc), moves=rr.ops)
    return dict(trip=lap["trip"], area=area, hard_before=used, old=survey["drags"],
                old_scan_seconds=round(survey["t"] - views[0]["t"], 3),
                alignment=stats, recorded=recorded, jpeg=raw, tests=samples)


def summarize(maps_seen, error):
    samples = [r["tests"][str(error)] for r in maps_seen]
    good = [s for s in samples if "error" not in s]
    sums = {k: sum(s[k] for s in good)
            for k in ("drags", "skipped_home", "refund_signal", "same_as_jpeg", "same_as_log", "same_redo", "same_extreme")}
    return dict(complete=len(good), failed=len(samples) - len(good), **sums)


def shelf(label, score, bank, base, rows, times=None):
    stars = tuple(tuple(sorted(row)) for row in rows)
    if not stars:
        raise ValueError(f"{label} 缺少货架")
    upper = [base + scoreplan.optimistic(bank, stars[:i]) for i in range(len(stars) + 1)]
    if min(upper) < score or upper != sorted(upper, reverse=True):
        raise ValueError(f"{label} 上界自检失败")
    first = next((i for i, v in enumerate(upper) if v < 51000), None)
    return dict(log=label, score=score, base=base, coins=bank, stars=stars, upper=upper, first_below_51000=first,
                seconds_to_shop_done=times)


def shelves(dirs, legacy_dates):
    checks = []
    if legacy_dates:
        for f in sorted((replay.SRC / "logs" / "输出").glob("*_maze.txt")):
            if not legacy_dates[0] <= f.name[:8] <= legacy_dates[1]:
                continue
            for i, (_, _, _, z) in enumerate(score_replay.valid(score_replay.read_log(f))):
                stars = [t[0] for t in z["shelves"]]
                if stars and all(len(row) == 3 and all(s in (1, 2, 3) for s in row) for row in stars):
                    score = z["final"][-1]
                    checks.append(shelf(f.stem[:15] + f"/{i+1}", score, z["bank"], score-z["pts"], stars))
    for folder in dirs:
        q = events(folder)
        final, done = last(q, "final_score"), last(q, "shop_done")
        if not final.get("score") or done.get("area") != 5:
            continue
        plans = [r for r in q if r["kind"] == "shop_plan" and r["area"] == 5]
        points = 200 * sum(2 if item[0] == "relic" else 1 for item in done["bought"])
        bank = done["coins"] + done["spent"]
        base = final["score"] - points
        forecast = last(q, "score_forecast")
        if (forecast.get("base"), forecast.get("coins")) != (base, bank):
            raise ValueError(f"{folder.name} 进店数据不符")
        rows = [[v[1] for v in r["rest"] if v[0] == "relic"] for r in plans]
        secs = [round(done["t"] - r["t"], 3) for r in plans]
        checks.append(shelf(folder.name[:18], final["score"], bank, base, rows, secs))
    return dict(n=len(checks), hit=sum(x["score"] >= 51000 for x in checks),
                below_at_entry=sum(x["first_below_51000"] == 0 for x in checks),
                new_below=sum(bool(x["first_below_51000"]) for x in checks),
                below_despite_hit=sum(x["score"] >= 51000 and min(x["upper"]) < 51000 for x in checks),
                checks=checks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, action="append", default=[], help="可选额外归档，按文件夹名去重")
    p.add_argument("--since", required=True, help="首局时间 YYYYMMDD-HHMMSS")
    p.add_argument("--until", required=True, help="末局时间，含该秒")
    p.add_argument("--version", required=True, help="本地国服版本号，必须通过规则校验")
    p.add_argument("--extra-shops-since", help="额外纳入此时间以后的事件日志末店，至 --since 之前")
    p.add_argument("--legacy-dates", nargs=2, help="更早的旧文本日志起止日期，含终止日，避免与事件日志重复")
    p.add_argument("--errors", nargs="+", type=int, default=[0, -12, 12], help="假定每次拖动多走的像素，可为负")
    p.add_argument("--window", action="store_true", help="另以模拟的连续位移检查高速窗口截图的逐帧跟踪")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.window:
        args.errors.append("window")
    if not verified(replay.ROOT / "state/pcrcalc_data", args.version):
        p.error("未能核实当前国服难度五的规则")
    start = args.extra_shops_since or args.since
    if args.legacy_dates and args.legacy_dates[1] >= start[:8]:
        p.error("旧文本日志和事件日志应使用不同日期")
    cv2.setNumThreads(1)
    book = PageBook(replay.SRC / "assets/pages")
    cfg = json.loads((replay.SRC / "config/settings.json").read_text("utf-8-sig"))
    dirs = {f.name: f for parent in args.archive + [replay.DEFAULT_LAPS] for f in parent.glob("20*_maze")
            if start <= f.name[:15] <= args.until and (f / "events.jsonl").is_file()}
    folders = [dirs[k] for k in sorted(dirs)]
    used = 0
    maps_seen, missing, align = [], [], Counter()
    for f in folders:
        if f.name[:15] < args.since:
            continue
        q = events(f)
        for e, v, motions, frames in scans(f, q):
            if frames is None:
                missing.append([last(q, "lap")["trip"], e["area"]])
                continue
            row = replay_map(q, e, v, motions, frames, book, cfg, args.version, used, args.errors)
            maps_seen.append(row)
            align.update(row["alignment"])
        if last(q, "reroll_hard"):
            used = min(used + 1, int(cfg["maze"]["hard_restart_max"]))
        if last(q, "lap_end").get("cleared"):
            used = 0
    if not maps_seen:
        p.error("没有包含完整截图的旧版地图")
    overview = dict(version=args.version, hard_cap=cfg["maze"]["hard_restart_max"],
                    n=len(maps_seen), missing=missing, alignment=align, old=sum(r["old"] for r in maps_seen),
                    old_scan_seconds=round(sum(r["old_scan_seconds"] for r in maps_seen), 2),
                    replay={str(n): summarize(maps_seen, n) for n in args.errors})
    shops = shelves(folders, args.legacy_dates)
    data = dict(summary=overview, shops=shops, maps=maps_seen)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    print(json.dumps(overview, ensure_ascii=False))
    print({k: v for k, v in shops.items() if k != "checks"})


if __name__ == "__main__":
    main()
