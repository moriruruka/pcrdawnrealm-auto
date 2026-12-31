#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""数据体检：检查这个 fork 自己的数据文件还站不站得住。

用法：
    python tools\validate_data.py                       # 查默认的项目（当前工作区的 src）
    python tools\validate_data.py --src <项目 src 目录> [--json]

查什么：
  1. 游戏资料快照 data/gamedata/cn_*.json —— 能不能读、版本号格式、关卡/角色/遗物/公会/印记/特别装备的数量下限
  2. data/enemies.json、data/events.json —— 能不能解析、条数够不够
  3. data/faces.json —— 头像库条数
  4. data/train/v3 的三份先验数据 —— 能不能解析、里面的角色编号有多少在游戏资料里查不到
  5. 账号 data/account.json —— 角色数、练度字段齐不齐

只读，不改任何文件。有 FAIL 时退出码 1（给 sync_upstream / 打包脚本当闸门用）。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SRC = Path(__file__).resolve().parents[1] / "src"

# 数量下限（国服 2026-11-30 那版的实测值再放宽一点，降到这个数以下基本就是文件被截断/换错）
MIN_QUEST = 250
MIN_UNIT = 280
MIN_RELIC = 90
MIN_GUILD = 8
MIN_MARK = 4           # 印记「系列」（火水风光暗…），不是单个遗物
MIN_ENEMY = 20         # data/enemies.json 的 enemies 段：画面上认敌人用的名字/别名（2026-11-30 那版 24 条）
MIN_EVENT = 3          # data/events.json 的 sources 段：事件数值的来源（国服录制/攻略站/社区表）
MIN_FACE = 250         # data/faces.json 的 faces 段：头像库


@dataclass
class Check:
    level: str          # PASS / WARN / FAIL
    name: str
    info: str = ""


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"没有这个文件：{path}") from None
    except json.JSONDecodeError as e:
        raise ValueError(f"不是合法 JSON（{e.msg} 第 {e.lineno} 行）：{path}") from None
    except OSError as e:
        raise ValueError(f"读不了（{e}）：{path}") from None


def _gamedata(src: Path, out: list[Check]):
    """游戏资料快照：优先用 longniang_pcr 自己的解析器（和运行时完全同一条路）。"""
    folder = src / "data" / "gamedata"
    snaps = sorted(folder.glob("cn_*.json"), reverse=True) if folder.is_dir() else []
    if not snaps:
        out.append(Check("FAIL", "游戏资料快照", f"{folder} 里没有 cn_*.json（跑一次工具，它会从模拟程序的库里重建）"))
        return None
    snap = snaps[0]
    gd = None
    try:
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from longniang_pcr.sim.gamedata import GameData   # noqa: PLC0415
        from longniang_pcr.sim.snapshots import verify
        gd = GameData.load(snap)
        verify(gd, snap.stem.removeprefix("cn_"))
    except Exception as e:                                # noqa: BLE001 - 体检就是把异常收成一行
        out.append(Check("FAIL", "游戏资料快照", f"{snap.name} 读不进来：{type(e).__name__}: {e}"))
        return None

    ver = str(getattr(gd, "version", "") or "")
    ok_ver = len(ver) == 12 and ver.isdigit()
    out.append(Check("PASS" if ok_ver else "FAIL", "快照版本号", f"{snap.name} → {ver or '（空）'}"))
    out.append(Check("PASS" if len(snaps) >= 1 else "FAIL", "快照份数", f"{len(snaps)} 份，最新 {snap.name}"))

    for label, got, low in (("关卡", len(gd.quests), MIN_QUEST), ("角色", len(gd.units), MIN_UNIT),
                            ("遗物", len(gd.relics), MIN_RELIC), ("公会", len(gd.guilds), MIN_GUILD),
                            ("印记", len(gd.marks), MIN_MARK)):
        lvl = "PASS" if got >= low else "FAIL"
        out.append(Check(lvl, f"游戏资料·{label}", f"{got}（下限 {low}）"))

    ex = len(getattr(gd, "ex_items", {}) or {})
    fmt = int(getattr(gd, "ex_format", 0) or 0)
    out.append(Check("PASS" if ex > 0 and fmt > 0 else "WARN", "特别装备",
                     f"{ex} 种，格式 {fmt}" + ("（旧快照没有主属性和词条，跑一次工具会重读库）" if fmt == 0 else "")))
    fes = len(getattr(gd, "fes", ()) or ())
    out.append(Check("PASS" if fes > 0 else "WARN", "公主庆典表", f"{fes} 个"))
    return gd


def _plain(src: Path, out: list[Check], rel: str, low: int, name: str, key: str = ""):
    path = src / rel
    try:
        data = _load_json(path)
    except ValueError as e:
        out.append(Check("FAIL", name, str(e)))
        return None
    if key and isinstance(data, dict):
        data = data.get(key) or {}
    n = len(data) if hasattr(data, "__len__") else 0
    lvl = "PASS" if n >= low else "WARN"
    out.append(Check(lvl, name, f"{n} 条（下限 {low}）"))
    return data


def _train(src: Path, out: list[Check], gd):
    """先验数据：能解析，而且里面的角色编号要能在游戏资料里查到（换了国服库、角色重编号就会对不上）。"""
    base = src / "data" / "train" / "v3"
    files = [("先验.json", "先验·elite/borrowed"), ("单人分_满练/训练数据.json", "先验·单人分(满练)"),
             ("单人分_低练度/训练数据.json", "先验·单人分(低练度)")]
    units = set(gd.units) if gd is not None else set()
    for rel, name in files:
        path = base / rel
        try:
            data = _load_json(path)
        except ValueError as e:
            out.append(Check("WARN", name, str(e)))
            continue
        ids = set()

        def walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if isinstance(k, str) and k.isdigit() and len(k) == 6:
                        ids.add(int(k))
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(data)
        if not ids or not units:
            out.append(Check("PASS", name, f"{path.stat().st_size // 1024} KB"))
            continue
        miss = ids - units
        frac = len(miss) / len(ids)
        lvl = "PASS" if frac < 0.02 else ("WARN" if frac < 0.1 else "FAIL")
        out.append(Check(lvl, name,
                         f"{path.stat().st_size // 1024} KB、角色 {len(ids)} 个，其中 {len(miss)} 个游戏资料里查不到"
                         + ("（数据没跟上，重算先验）" if miss else "")))


def _account(src: Path, out: list[Check]):
    from longniang_pcr.account import profiles
    from longniang_pcr.account.store import Account
    path = profiles.active_path(src)
    try:
        acc = Account.load(path)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError) as e:
        out.append(Check("FAIL", "账号练度", str(e)))
        return
    units = acc.units
    lvl = "PASS" if len(units) >= 50 else "WARN"
    out.append(Check(lvl, "账号练度", f"{len(units)} 个角色，{path.stat().st_size // 1024} KB"))


def run(src: Path) -> list[Check]:
    out: list[Check] = []
    if not (src / "longniang_pcr").is_dir():
        return [Check("FAIL", "项目目录", f"{src} 里没有 longniang_pcr（--src 要指到 src 目录）")]
    gd = _gamedata(src, out)
    from longniang_pcr.sim.request import REQUEST_FORMAT
    try:
        from data_guard import validate, FILES
    except ModuleNotFoundError:
        from tools.data_guard import validate, FILES
    try:
        tables = validate(src)
        out.append(Check("PASS", "公共数据完整性", "6 份表的结构、字段、取值和关卡一致性检查通过"))
        version = tables[FILES[4]]["version"]
        cn = next(s for s in version["data"].split(",") if len(s) == 12 and s.isdigit())
        matches = gd and gd.version == cn and version["request"] == REQUEST_FORMAT
        detail = f"公共训练使用国服 {cn}，请求格式 {version['request']}。当前国服 {getattr(gd, 'version', '未知')}，请求格式 {REQUEST_FORMAT}"
        out.append(Check("PASS" if matches else "WARN", "公共评分时效", detail +
                         ("" if matches else "。仅用于排序，最终以本地模拟为准。可重新生成账号评分。")))
    except ValueError as e:
        out.append(Check("FAIL", "公共数据完整性", str(e)))
    _plain(src, out, "data/enemies.json", MIN_ENEMY, "敌人表", key="enemies")
    _plain(src, out, "data/events.json", MIN_EVENT, "事件表", key="sources")
    _plain(src, out, "data/faces.json", MIN_FACE, "头像库", key="faces")
    _train(src, out, gd)
    _account(src, out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="检查本项目的数据文件是否完整、是否跟得上国服数据")
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC, help="项目 src 目录")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args(argv)

    checks = run(a.src)
    bad = [c for c in checks if c.level != "PASS"]
    if a.json:
        print(json.dumps({"src": str(a.src), "ok": not any(c.level == "FAIL" for c in checks),
                          "checks": [c.__dict__ for c in checks]}, ensure_ascii=False, indent=2))
    else:
        for c in checks:
            print(f"{c.level:4} {c.name:<18} {c.info}")
        n_fail = sum(1 for c in checks if c.level == "FAIL")
        n_warn = sum(1 for c in checks if c.level == "WARN")
        print(f"\n合计 {len(checks)} 项：{len(checks) - n_fail - n_warn} 通过、{n_warn} 提醒、{n_fail} 失败")
        if not bad:
            print("数据没问题，可以开跑。")
    return 1 if any(c.level == "FAIL" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
