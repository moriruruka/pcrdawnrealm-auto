"""从当前模拟服务正在用的国服库复核难度五的地图长度、分值和刷新规则。"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3

# 各区域的可走列数，不含起点。国服背景表另计一个起点。
COLUMNS = (5, 6, 6, 7, 7)
EXPECTED = {
    100: 2, 101: 300, 102: 600,
    **{i: 500 for i in range(201, 206)}, **{i: 100 for i in range(211, 216)},
    221: 100, 222: 200, 223: 100, 224: 1000, 225: 1500,
}


def verified(persistent: Path, version: str) -> bool:
    """不修改数据库和快照。旧库缺表、版本不符或规则改变时禁用依赖这些规则的捷径。"""
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{12}", version):
        return False
    db = persistent / f"prod{version}.db"
    try:
        if not db.is_file():
            return False
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", timeout=.3, uri=True)) as c:
            difficulty = c.execute(
                "SELECT score_rate, map_group_id FROM labyrinth_difficulty_data WHERE difficulty=5"
            ).fetchall()
            areas = c.execute('SELECT area_id, "column" FROM labyrinth_map_bg_data ORDER BY area_id').fetchall()
            settings = c.execute("SELECT setting_id, value FROM labyrinth_setting").fetchall()
        values = dict(settings)
        return (difficulty == [(200, 5)] and areas == [(i, n + 1) for i, n in enumerate(COLUMNS, 1)]
                and len(values) == len(settings) and all(values.get(k) == v for k, v in EXPECTED.items()))
    except (OSError, sqlite3.Error):
        return False
