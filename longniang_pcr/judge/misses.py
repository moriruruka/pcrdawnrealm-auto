"""首领失信记录：模拟程序对某几只首领的胜率判得偏乐观。

2026-12-11 实测（logs/laps/20261211-152923_01_maze，区域 3 首领 770331901「厄勒克特拉夫人」）：
判断模块用当时的 16 件遗物 + 405 金币算「5 个种子全赢、41.7 秒、打掉 100%」，离线复算也确实是 5/5 全赢，
但真打 32 秒全灭、敌人只掉到约 63%。模拟程序是第三方的（PCRCalculatorServer 2.11.1），不改它，
就只能把「这只首领判错过」记下来：以后再判它，日志里会带一句提醒，人看得见；同时给判断加一档保守余量。

记在 data/learned/boss_miss.json：
    {"770331901": {"n": 1, "last": "2026-12-11 16:00", "share": 0.63, "said": true}}
n = 判赢却输掉的次数；share = 输的那次实际打掉的比例；said = 这局已经提醒过（免得每场都刷屏）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class MissBook:
    """读 / 写「判错过哪些首领」。没有文件就当成空表（第一次跑不会有这个文件）。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self.data: dict[str, dict[str, Any]] = {}
        self._said: set[str] = set()
        self.load()

    # ------------------------------------------------------------ 读写
    def load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            got = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 —— 文件坏了就当没有，不挡着开跑
            return
        if isinstance(got, dict):
            self.data = {str(k): v for k, v in got.items() if isinstance(v, dict)}

    def save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:  # noqa: BLE001 —— 存不下来不影响这一局，下次少一次提醒而已
            pass

    # ------------------------------------------------------------ 查询
    def times(self, quest: int) -> int:
        """这只首领「判赢却输了」过几次。"""
        return int(self.data.get(str(int(quest)), {}).get("n", 0) or 0)

    def risky(self, quest: int) -> bool:
        return self.times(quest) > 0

    def warn(self, quest: int) -> str:
        """判断这只首领时要说的一句（同一局同一只只给一次，别每场都刷）。"""
        key = str(int(quest))
        rec = self.data.get(key) or {}
        n = int(rec.get("n", 0) or 0)
        if n <= 0 or key in self._said:
            return ""
        self._said.add(key)
        share = rec.get("share")
        was = f"，上次实际只打掉 {float(share) * 100:.0f}%" if isinstance(share, (int, float)) else ""
        return (f"注意：这只首领模拟判赢过 {n} 次、真打却输了{was}——模拟程序对它的机制估得偏乐观，"
                f"这次的胜率只能当参考。")

    def reset_said(self) -> None:
        """开新一局：提醒重新算一次。"""
        self._said.clear()

    # ------------------------------------------------------------ 记账
    def note(self, quest: int, share: float | None = None) -> None:
        """判赢却输了一场：记一笔（判错、但不算程序的 bug，是模拟程序的建模偏乐观）。"""
        key = str(int(quest))
        rec = self.data.setdefault(key, {"n": 0, "share": None})
        rec["n"] = int(rec.get("n", 0) or 0) + 1
        rec["last"] = time.strftime("%Y-%m-%d %H:%M")
        if isinstance(share, (int, float)):
            rec["share"] = round(float(share), 3)
        self.save()
