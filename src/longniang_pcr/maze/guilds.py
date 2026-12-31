"""公会：国服现在十个公会都能选，不再只认慈乐之音。

- 名字和认它用的关键字在 GUILDS 里（公会选择页上「王宫骑士团」下面还有一行（NIGHTMARE），「美食殿」有的地方写「美食殿堂」，所以按关键字认）；
- 「刷分」= 不指定公会，让工具按理论单局均分挑（THEORY 表）：现在恒定给咲恋救济院，
  和历史成绩无关——历史只有几十局、单局标准差 450~800 分，拿它比较 200 分的真实差距只会被噪声带走；
- 每局走到最终首领跟前时算的“打掉最终首领能得多少分”、用了多久，按公会记在 data/learned/guilds.json。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

# (标准名, 认它用的关键字——公会选择页上读到的字里有其中一个就算)
GUILDS: list[tuple[str, tuple[str, ...]]] = [
    ("咲恋救济院", ("咲恋救济院", "救济院", "咲恋")),
    ("王宫骑士团", ("王宫骑士团", "骑士团", "NIGHTMARE")),
    ("美食殿堂", ("美食殿",)),
    ("拉比林斯", ("拉比林斯", "拉比林")),
    ("破晓之星", ("破晓之星", "破晓")),
    ("慈乐之音", ("慈乐之音", "慈乐")),
    ("恶魔伪王国军", ("恶魔伪王国军", "伪王国军", "伪王国")),
    ("伊丽莎白牧场", ("伊丽莎白牧场", "伊丽莎白", "牧场")),
    ("墨丘利财团", ("墨丘利财团", "墨丘利", "财团")),
    ("暮光流星群", ("暮光流星群", "流星群", "暮光")),
]
NAMES = [n for n, _k in GUILDS]
SCORE = "刷分"                  # 界面和设置里的特殊选项：让工具自己挑分最高的公会
SCORE_DEFAULT = "咲恋救济院"
MARKS = {"慈乐之音": "guild_cile"}      # 有名字模板的公会（没有读字的组件时也认得出）
MIN_RUNS = 3                     # 只给历史表做提示用，不再参与选会
KEEP = 60                       # 每个公会留最近这么多局的成绩

# ---- 理论单局均分（难度 5、满格 31 格 / 5 区域 / 普通 6 / 极难 6 / 首领 2）----
# 分数只认件数：score = 30,400 + 200×角色 + 400×遗物。
# 基线：非商店 43,486 分（7 局完赛实测均值，sd 777）+ 商店 6,877 分（shopplan DP 期望）= 50,363。
# 各家只在「经济词条」上有差别，战力类词条只影响速度（每快 1 秒 ≈ +15 金币 ≈ +4 分），不进这张表。
# 口径：基准价按「原价 × 0.75」算（局外强化的 -25%），公会的商店折扣与它加算；每分成本按遗物星级与印记分别折算。
THEORY_BASE = 50_363
THEORY: dict[str, tuple[int, str]] = {
    # 公会: (理论均分, 依据)
    "咲恋救济院": (THEORY_BASE + 859, "商店价 ×13/15（-10% 与强化节点的 -25% 加算）：同样 27,700 币多买 4,262 币的货"),
    "拉比林斯": (THEORY_BASE + 600, "开局白送 1 件 ★1 遗物（+400）与菈比莉斯塔加入（+200）；只在开局触发一次"),
    "美食殿堂": (THEORY_BASE, "只有战力类词条（生命/伤害 +15%）"),
    "破晓之星": (THEORY_BASE, "只有战力类词条（属性加成 +50%、免一次败北）"),
    "王宫骑士团": (THEORY_BASE, "只有战力类词条"),
    "慈乐之音": (THEORY_BASE, "只有战力类词条"),
    "恶魔伪王国军": (THEORY_BASE, "只有战力类词条"),
    "伊丽莎白牧场": (THEORY_BASE, "只有战力类词条"),
    "暮光流星群": (THEORY_BASE, "只有战力类词条"),
    "墨丘利财团": (THEORY_BASE - 1_050, "起手 +3,000 换收入 ×0.70（叠乘）：净少 4,513 币"),
}
# 刷分实际锁死的那家：理论均分最高的
SCORE_BEST = max(THEORY, key=lambda g: THEORY[g][0])


def canon(name: Any) -> str | None:
    """你写的名字 → 标准名（“美食殿”“救济院”“王宫骑士团（NIGHTMARE）”都认）。认不出返回 None。"""
    t = str(name or "").replace(" ", "").replace("（", "(").upper()
    if not t:
        return None
    for std, keys in GUILDS:
        if t == std.upper() or any(k.upper() in t for k in keys) or (len(t) >= 2 and t in std.upper()):
            return std
    return None


def keys_of(name: str) -> tuple[str, ...]:
    for std, keys in GUILDS:
        if std == name:
            return keys
    return (name,) if name else ()


def matches(name: str, text: str) -> bool:
    """公会选择页上读到的这一块字是不是这个公会的名字。"""
    t = text.replace(" ", "").replace("　", "").upper()
    return any(k.upper() in t for k in keys_of(name))


def mark_of(name: str) -> str:
    return MARKS.get(name, "")


class GuildBook:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.runs: dict[str, list[dict[str, Any]]] = {}
        if self.path is not None and self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                self.runs = {str(g): [r for r in rs if isinstance(r, dict)] for g, rs in (d.get("runs") or {}).items() if isinstance(rs, list)}
            except (OSError, ValueError, AttributeError):   # 文件坏了：当没有成绩，从头攒
                self.runs = {}

    def record(self, guild: str, score: int | None, minutes: float | None = None, result: str = "") -> None:
        """记一局。result："final" 走到最终首领跟前（撤退）/ "cleared" 打通 / 其他（没走完的不算进平均分）。"""
        if not guild:
            return
        rs = self.runs.setdefault(guild, [])
        rs.append({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "score": int(score) if score else None,
                   "minutes": round(float(minutes), 1) if minutes else None, "result": result})
        del rs[:-KEEP]

    def save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"runs": self.runs}, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def scored(self, guild: str) -> list[int]:
        return [int(r["score"]) for r in self.runs.get(guild, []) if r.get("score") and r.get("result") in ("final", "cleared")]

    def avg(self, guild: str) -> tuple[float, int]:
        s = self.scored(guild)
        return (sum(s) / len(s), len(s)) if s else (0.0, 0)

    def pick_for_score(self, default: str = SCORE_BEST, min_runs: int = MIN_RUNS) -> tuple[str, str]:
        """「刷分」这一局打哪个公会：按理论单局均分挑，不看历史成绩。

        以前是按历史平均分挑，问题是单局标准差 450~800 分、凑够 MIN_RUNS=3 局的均值标准误还有 ±580，
        而被比较的真实差距只有 200~860 分——结果就是被噪声带着换会，最后锁死在某一家里。现在恒定给
        理论最高的那家（SCORE_BEST，当前咲恋救济院），历史成绩只留作看板和复盘用。
        """
        best = default if default in THEORY else SCORE_BEST
        for g in THEORY:                             # default 传了别的公会也按理论排一遍
            if THEORY[g][0] > THEORY[best][0]:
                best = g
        score, why = THEORY[best]
        margin = score - min(v[0] for v in THEORY.values())
        seen = len(self.scored(best))
        tail = f"；它自己记过 {seen} 局、历史均值 {self.avg(best)[0]:,.0f}" if seen else ""
        return best, f"理论单局均分 {score:,} 分（比最差的公会高 {margin:,}）——{why}{tail}"

    def theory_table(self) -> list[dict[str, Any]]:
        """理论均分表，从高到低，附带历史局数与均值（历史只作参考，不参与挑选）。"""
        out = []
        for g, (s, why) in THEORY.items():
            a, n = self.avg(g)
            out.append({"guild": g, "theory": s, "why": why, "avg": round(a) if n else None, "scored": n})
        return sorted(out, key=lambda r: -r["theory"])

    def table(self) -> list[dict[str, Any]]:
        """每个打过的公会一行：局数、平均估分、最高估分、平均用时。按平均估分从高到低。"""
        out = []
        for g, rs in self.runs.items():
            s = self.scored(g)
            mins = [float(r["minutes"]) for r in rs if r.get("minutes") and r.get("result") in ("final", "cleared")]
            out.append({"guild": g, "runs": len(rs), "scored": len(s), "avg": round(sum(s) / len(s)) if s else None, "best": max(s) if s else None,
                        "minutes": round(sum(mins) / len(mins), 1) if mins else None})
        return sorted(out, key=lambda r: -(r["avg"] or 0))

    def lines(self) -> list[str]:
        top = self.theory_table()[0]
        out = [f"  刷分按理论均分挑公会：{top['guild']} {top['theory']:,} 分/局（{top['why']}）。"]
        rows = [r for r in self.table() if r["scored"]]
        if rows:
            out.append("  各公会的成绩（走到最终首领跟前时算的“打掉它能得多少分”，只作参考）：" + "；".join(
                f"{r['guild']} 平均 {r['avg']:,}、最高 {r['best']:,}（{r['scored']} 局" + (f"，一局约 {r['minutes']:.0f} 分钟" if r["minutes"] else "") + "）" for r in rows) + "。")
        return out