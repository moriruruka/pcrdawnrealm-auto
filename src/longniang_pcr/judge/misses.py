"""记录模拟与实战结果不一致的首领。

按关卡编号在本机统计模拟判胜却实战失利的次数、最近一次时间与伤害比例。
每局首次遇到同一首领时提示，提示状态只保留在内存。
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
        try:
            return max(0, int(self.data.get(str(int(quest)), {}).get("n", 0) or 0))
        except (TypeError, ValueError, OverflowError):
            return 0

    def risky(self, quest: int) -> bool:
        return self.times(quest) > 0

    def warn(self, quest: int) -> str:
        """判断这只首领时要说的一句（同一局同一只只给一次，别每场都刷）。"""
        key = str(int(quest))
        rec = self.data.get(key) or {}
        n = self.times(quest)
        if n <= 0 or key in self._said:
            return ""
        self._said.add(key)
        share = rec.get("share")
        was = f"，上次实际只打掉 {float(share) * 100:.0f}%" if isinstance(share, (int, float)) else ""
        return (f"这只首领曾有 {n} 场模拟判赢、实战失利的记录{was}。"
                "模拟通过率只统计本次测试，实战仍有风险。")

    def reset_said(self) -> None:
        """开新一局：提醒重新算一次。"""
        self._said.clear()

    # ------------------------------------------------------------ 记账
    def note(self, quest: int, share: float | None = None) -> None:
        """记录一次预测偏差，原因需结合当时的阵容、练度和战斗过程核对。"""
        key = str(int(quest))
        rec = self.data.setdefault(key, {"n": 0, "share": None})
        rec["n"] = self.times(quest) + 1
        rec["last"] = time.strftime("%Y-%m-%d %H:%M")
        if isinstance(share, (int, float)):
            rec["share"] = round(float(share), 3)
        self.save()
