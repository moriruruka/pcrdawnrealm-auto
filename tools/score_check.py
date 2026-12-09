
r"""按游戏的计分规则把一局的分重算一遍，和游戏结算时报的数对账。

分数公式（逐项都由真机结算值核对过）：
    score = 2 × (100×格数 + 500×区域数 + 100×角色 + 200×遗物
                 + 100×普通战胜场 + 1000×极难战胜场 + 1500×首领战胜场)

用法：
    python tools\score_check.py                 # 检查全部有结算分的局
    python tools\score_check.py <lap目录>        # 只检查一局
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

MAX_TILES = 31

W = {"tile": 100, "area": 500, "char": 100, "relic": 200, "normal": 100, "extreme": 1000, "boss": 1500}


def load(lap: Path) -> list[dict]:
    path = lap / "events.jsonl"
    return [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines() if s.strip()]


def measure(ev: list[dict]) -> dict:
    """从事件流里量出计分的每一项。"""
    hud = [e for e in ev if e.get("kind") == "hud"]
    tiles = max((int(e.get("moves") or 0) for e in hud), default=0) or sum(1 for e in ev if e.get("kind") == "move_type")
    # 走上「最终首领」那格以后就不再读 hud 了，最后一步会漏掉；打掉了就补一格。
    # 一张图从头走到尾就是 31 格（5 个区域各 5~7 层），日志多记的（重进同一格）按 31 封顶。
    boss_won = any(e.get("kind") == "battle_end" and e.get("battle") == "boss" and e.get("result") == "win" for e in ev)
    last_hud = max((float(e.get("t") or 0) for e in hud), default=0.0)
    boss_at = max((float(e.get("t") or 0) for e in ev if e.get("kind") == "battle_end" and e.get("battle") == "boss"), default=0.0)
    if boss_won and boss_at > last_hud:
        tiles = min(tiles + 1, MAX_TILES)
    area = max((int(e.get("area") or 0) for e in ev if isinstance(e.get("area"), int)), default=0)
    fin = next((e for e in ev if e.get("kind") == "final_score"), None)
    chars = int(fin.get("chars") or 0) if fin else max((int(e.get("chars") or 0) for e in hud), default=0)
    relics = int(fin.get("relics") or 0) if fin else max((int(e.get("relics") or 0) for e in hud), default=0)
    wins = [e for e in ev if e.get("kind") == "battle_end" and e.get("result") == "win"]
    normal = int(fin.get("normal") or 0) if fin else sum(1 for e in wins if e.get("battle") == "normal")
    extreme = int(fin.get("extreme") or 0) if fin else sum(1 for e in wins if e.get("battle") == "extreme")
    boss = sum(1 for e in wins if e.get("battle") == "boss")
    # 走到最终首领跟前、没勾「使用门票」就停下：final_score 是「打掉它以后会得多少」的预估，
    # 少算走上首领格那一步和那个首领（2026-12-07 20:38 那局就是这种），补上才对得上。
    ends = [e for e in ev if e.get("kind") == "lap_end"]
    cleared = any(e.get("cleared") for e in ends)
    at_final = bool(ends) and not cleared and any(e.get("at_final") for e in ends)
    if at_final:
        tiles += 1
        boss += 1
    return {"tile": tiles, "area": area, "char": chars, "relic": relics, "normal": normal, "extreme": extreme, "boss": boss,
            "score": int(fin.get("score") or 0) if fin else 0, "cleared": cleared, "estimated": at_final}


def report(lap: Path) -> bool:
    ev = load(lap)
    m = measure(ev)
    pieces = {k: m[k] * W[k] for k in W}
    got, said = 2 * sum(pieces.values()), m["score"]
    if not said:
        tag = "没结算分"
    elif got == said:
        tag = "一致（真机结算）" if m["cleared"] else "一致（预估：走到最终首领跟前，没打）"
    else:
        tag = f"对不上，差 {got - said:+d}"
    print(f"{lap.name}  {tag}")
    print("    " + " + ".join(f"{W[k]}×{m[k]}" for k in W) + f" = {sum(pieces.values())} → ×2 = {got}")
    print("    结算分 " + (str(said) if said else "—"))
    return not said or got == said


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parent.parent
    laps = [Path(a) for a in argv[1:]] or sorted((root / "data" / "laps_archive").glob("*/"))
    if not laps:
        laps = sorted(p.parent for p in Path(r"D:\ProgramFiles\AGY\pcr-dawnrealm\src\logs\laps").glob("*/events.jsonl"))
    ok = True
    for lap in laps:
        if not (lap / "events.jsonl").is_file():
            continue
        ok &= report(lap)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))