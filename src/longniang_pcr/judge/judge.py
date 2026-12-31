"""判断模块：开局选谁、这一仗用哪队、选哪件遗物、招谁、印记怎么点、事件怎么选。

照《黎明界迷宫：各功能怎么判断》的「快速判断」做（正常判断 = 完整方法在训练和终检里当参考答案）：
- 普通 / 极难：整段时间给一次一队搜索（爬山 + 高斯过程的混合，onet.quick_one），先验用单人分，开局用三种先验各自的最好队加借来的强队。
- 首领：时间按 50% / 25% / 12% 分给第一、二、三队，剩下的做修补（boss.quick_boss）；一队打得死就不组别的队。
- 选遗物 / 选人 / 印记 / 公会管理协会：先找基准队，再量每个选项「带上它比基准队好多少」（choice）。
- 开局：粗筛 → 在线模型 → 逐轮淘汰（opening.quick_guild）。
- 战斗一开打，后台就对这一场跑正常判断（完整方法：普通 / 极难 onet.full_one，首领 boss.full_boss），把正在打的队和输过的队排除
  （用户 12-02、12-04 定的：快速判断的队先进去打，打的同时跑正常判断，万一因为随机因素打输了，重打用正常判断的结果）。
  打输了要重打时：正常判断算完了就用它的结果；没算完就先用它目前找到的最好的那队打，重打的时候接着算（prepare_retry、_retry_answer）。
都只通过模拟接入问 PCRCalculator，这里不看屏幕、不点游戏，也不算任何战斗数值。每类问题有时限（设置里的 judge.seconds），
按时限的九成收手；等待的空闲时间在后台提前算接下来要打的关（结果记在同一份记账里，到问的时候直接接上）。

几件只能近似的事（结果里写明，实机核对时看）：
- 普通战斗认不出是哪一关：按这一层全部普通关卡里最难的几关找队（「通用队」），时间够再拿全部关卡验一遍。
- 首领战几队接力：模拟程序每场都按满血开打，所以每队单独算打掉主敌人多少血，合计要比血量多出一截（boss.RELAY_MARGIN）才当打死。
"""
from __future__ import annotations

import dataclasses
import difflib
import random
import re
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Iterable

from longniang_pcr.judge import boss as B
from longniang_pcr.judge import choice as C
from longniang_pcr.judge import search as S
from longniang_pcr.judge import opening as O
from longniang_pcr.judge import pools as P
from longniang_pcr.judge.answers import BATTLE_CN, Choice, TeamAnswer
from longniang_pcr.judge.misses import MissBook
from longniang_pcr.judge.onet import Budget, Shooter as _Shooter, full_one, quick_one
from longniang_pcr.judge.prior import CHOICE_BASE_W, UNIT_ORDER_W, Priors
from longniang_pcr.judge.search import SEEDS, Evaluator, QuestInfo, Situation, Team, norm
from longniang_pcr.sim.availability import UnitCoverage
from longniang_pcr.sim.simulator import SimDown, SimNet

# 画面上的敌人名 → 数据库里的名字（黎明界的「装置」在数据库里叫「·遗物」）。都是游戏里的名字对照，实机核对时再看。
ENEMY_ALIASES = {"炸弹装置": "爆炸·遗物", "破防装置": "破坏·遗物", "护盾装置": "护盾·遗物", "回复装置": "治愈·遗物",
                 "攻击装置": "攻击·遗物", "诅咒装置": "诅咒·遗物", "蜂后": "黄蜂女王"}
NAME_CUTOFF = 0.8
DEFAULT_SECONDS = {"开局": 5, "普通战斗": 5, "极难战斗": 5, "首领战": 5, "选遗物": 5, "选人": 5, "印记": 5, "事件": 5}   # 快速判断一律 5 秒（用户 12-03 定）
TIME_SAFETY = 0.9               # 按时限的九成收手（文档：5 秒的题用 4.5 秒）
SEED_CERTAIN = 1.0 - 1e-9       # 5 个种子全赢：判「这一队稳了」，不再配保险队（2026-12-08）
SPEED_FINALS = 6                # 竞速口径下「补齐 5 个种子」的队数（默认 verify_top = 3）：
                                # 粗排名只看种子 666，单种子的用时会被一次暴击拉偏，多看几支才挑得到真正最快的那支
SCREEN_QUESTS = 6               # 通用队：先在最难的这么多关上找
GRACE = 120.0                   # 时限到了一场都还没算出来（模拟程序第一次读资源）：最多再等这么久
BASE_SHARE = {"选遗物": 0.7, "选人": 0.6, "印记": 0.6, "事件": 0.6}   # 选择题：找基准队用多少时间
BACKGROUND_STEP = 0.6           # 后台一小步算多久
FULL_MAX_SECONDS = 900.0        # 战斗时在后台跑的正常判断：一道题最多算这么久（不算让开的时间），到了就按目前最好的收尾
PRE_KINDS = ("pre_one", "pre_boss")   # 进入区域 3 / 区域 5 以后趁道中空闲提前算首领（完整方法；2026-12-04 你定的节点）
PRE_SLICE = 12.0                # 提前算首领一次连着算多久，到了就排到后台别的题后面（普通战、极难的提前算也轮得到）
PRE_CARRY = 8                   # 局面变了（来了人、拿了遗物、金币变了）换新局面接着算：上一个局面最好的几队带过去当起点
PRE_TRUST = 8.0                 # 打首领时提前算的局面就是现在这个、在这个局面上至少算了这么久：几队接力直接用它的方案，不再快速判断
# 提前算首领时，局面比到哪一层算「同一个」：看阵容、遗物、难度、借来的角色，**不看金币**。
# 2026-12-11 实测：金币一变（逛完商店 8,715 → 405）就让整道提前算重开，一局重开了 5 次、后台永远收敛不了；
# 而金币只喂给「普攻强化 = 金币 × 0.01」那一件遗物，同一队打同一只首领、金币取 405 / 4,000 / 8,715，
# 结果几乎不变（_probe/coin_effect.py：三档都是输、帧数差 < 1%）。所以金币不参与比较。
FULL_ONE = {"cores": 2, "patience": 3, "top_repl": 3, "repl_rounds": 2}    # 普通 / 极难的完整方法（文档「普通战斗和极难战斗」）
BACKGROUND_STEPS = 40           # 一道题后台最多算这么多步
# 道中提前算连结印记（2026-12-05 你要的）：下一格是连结印记格子时，后台把五个属性的随机印记 ×3 一起量，到了印记页面直接挑
PRE_MARK_SECONDS = 9.0          # 一个局面一共算这么久（实际算的时间，让开的不算）；当场答题是 4.5 秒、只量给的三个
PRE_MARK_BASE = 4.5             # 其中找基准队用这么久（当场答题是 2.7 秒）
MARK_TILE = tuple(P.MarkOption("random", 3, "talent", i) for i in range(1, 6))    # 连结印记格子给的是这五种里的三个（真机：「火属性的随机印记×3」）

# 2026-12-07 策略调整「发挥最大效能」以后加的硬预算：
# 以前后台一小步接一小步地算、没有总量上限，模拟程序 16 个线程一直是满的（缓存账本 34~40 场/秒），
# 模拟器渲染抢不到核、整局被拖长。这里三道闸：每道题最多算多少场、后台算多久歇多久、后台最多占整机 CPU 多少。
MAX_SIMS = 600                 # 每道题最多真算多少场（缓存里查到的不算）；以前最坏一道题 2304 场、超时 4 倍
                               # 2026-12-07：400 卡在正常题的上沿（实测 100~450 场）会误伤，600 只是防 2304 场那种暴走的保险丝
MAX_WALL = 0.0                 # 另外按墙钟再卡一道（秒；0 = 只按 judge.seconds 的九成）
BG_SIMS = 4000                # 后台一道「完整判断」最多算多少场，到了就按目前最好的收尾
BG_MAX_SECONDS = 90.0          # 后台一道「整关预计算」最多连着算多久（秒）：2026-12-07 实测有一道算了 353 秒最后被取消，
                               # 算出来的场次都在缓存里、取消不亏，但一直占着核让模拟器掉帧。到了就先收尾、留着已算的
BG_RATIO = 0.5                 # 后台算多久、歇多久（0.5 = 算 1 秒歇 1 秒，让模拟器一直有核可用）
BG_SHARE = 0.30                # 后台最多占整机 CPU 的三成（Job 对象硬限额，见 ops/perf.Gate）
FG_SHARE = 1.0                 # 当场答题：放开


def relic_star(r: Any) -> int:
    """一件遗物几星：游戏资料的稀有度（1～3）；平常卖 9999 的那五件（标记 5）在商店里是 ★4（商店的价目表：★4 平常 7499 = 9999 打七五折）。"""
    return 4 if int(getattr(r, "price", 0) or 0) >= 9999 else int(getattr(r, "rarity", 0) or 0)


class JudgeDown(Exception):
    """判断模块答不了（没接模拟、又没有训练数据）。迷宫流程见到它就停下。"""


class Judge:
    def __init__(self, sim: Any, account: Any, cfg: dict[str, Any], log: Any = None):
        self.sim, self.account, self.cfg, self.log = sim, account, cfg, log
        jc = dict(cfg.get("judge") or {})
        self.limits = {**DEFAULT_SECONDS, **(jc.get("seconds") or {})}
        self.difficulty = int((cfg.get("maze") or {}).get("difficulty", 5) or 5)
        self.start_coins = int((cfg.get("maze") or {}).get("start_coins", 5000) or 0)
        self.boss_teams = max(1, int(jc.get("boss_teams", 3) or 3))
        # 首领战先只编 1 队（竞速：用时越短金币越多、分越高），一队打不死才按 boss_teams 队接力。
        self.boss_one_team = bool(jc.get("boss_one_team", True))
        self.background_on = bool(jc.get("background", True))
        self.retry_policy = jc.get("retry_policy", "adaptive")
        self.search_mode = jc.get("search_mode", "standard")
        self.score_mode = jc.get("score_mode", "original")
        self.candidates = None
        self.max_sims = max(0, int(jc.get("max_sims", MAX_SIMS) or 0))
        # 打分口径（legacy / robust / speed，见 search.py 的注释）与「补全部种子」的队数（两阶段多保真）：
        # speed = 竞速（默认）：胜率一样就挑赢得最快的那支——金币和分数按剩余秒数给，越快拿得越多。
        # 3 = 老行为（前 3 名补 5 个种子）；调大 = 同样时间粗筛出来的前几名都补齐种子，少被 1 个种子的噪声骗。
        self.objective = str(jc.get("objective") or "speed")
        S.set_objective(self.objective, jc.get("robust_eta"))
        self.verify_top = max(1, int(jc.get("verify_top", 3) or 3))
        self.max_wall = max(0.0, float(jc.get("max_wall", MAX_WALL) or 0.0))
        self.bg_sims = max(0, int(jc.get("background_sims", BG_SIMS) or 0))
        self.bg_max_seconds = max(0.0, float(jc.get("background_max_seconds", BG_MAX_SECONDS) or 0.0))
        self.bg_ratio = min(1.0, max(0.05, float(jc.get("background_ratio", BG_RATIO) or BG_RATIO)))
        self.bg_share = min(1.0, max(0.05, float(jc.get("background_share", BG_SHARE) or BG_SHARE)))
        self.fg_share = min(1.0, max(0.05, float(jc.get("foreground_share", FG_SHARE) or FG_SHARE)))
        self.perf_level = str(jc.get("perf_level") or "") or None     # 性能档位（run.py 设进来）：当场答题按这一档的优先级
        if self.perf_level in ("低", "中"):
            limits = {"低": (0.08, 0.125), "中": (0.20, 0.50)}[self.perf_level]
            self.bg_share = min(self.bg_share, limits[0])
            self.fg_share = min(self.fg_share, limits[1])
        self._cgate: Any = None                 # Job 对象的 CPU 速率上限（见 ops/perf.Gate；start() 里建）
        self._gate_last: tuple[bool, bool] | None = None    # 最近一次切档（live, 成没成）：只有变了才记一笔，免得刷屏
        self._fg_prio = 0x00000020              # 当场答题时的优先级（普通）；_start_gate 里按档位改
        self._bg_prio = 0x00004000              # 后台：低于正常
        self.root = Path(cfg.get("root") or ".")
        self.gd = None
        self.priors: Priors | None = None
        self.units: dict[int, str] = {}
        self.coverage: UnitCoverage | None = None
        self._skipped: set[tuple[int, bool]] = set()
        self.relics: dict[int, dict[str, Any]] = {}
        self.hello: dict[str, Any] = {}
        self.evs: dict[tuple, Evaluator] = {}
        self._work = threading.Lock()                  # 同一时间只有一道题在用模拟程序
        self._urgent = threading.Event()               # 有当场要答的题：后台先让开
        self._hold = 0                                 # 战斗这种「一段时间不会问我任何题」的空档计数（见 hold/release）
        self._queue: list[tuple] = []
        self._queue_lock = threading.Lock()
        self._closed = threading.Event()
        self._full: dict[tuple, _Full] = {}            # 战斗时在后台跑的正常判断（见 prepare_retry）；进入区域 3 / 5 以后提前算的首领（见 pre_boss）
        self._pre_said: set[Any] = set()               # 这一局里已经说过的（「开始提前算」「首领是谁没看到，不提前算」）
        self._marks: dict[tuple, _MarkPre] = {}        # 道中提前算的连结印记（见 pre_marks；只留最新的一个局面）
        self._nudge = threading.Event()                # 排进了提前算印记：正在算的首领一段先停下让它（它要赶在走到印记格之前算完）
        self._thread: threading.Thread | None = None
        # 判错过哪些首领（模拟程序判赢、真打却输）：记在 data/learned/boss_miss.json，判它的时候提醒一句（2026-12-11）
        self.miss = MissBook(Path(self.root) / "data" / "learned" / "boss_miss.json")

    # ---------------------------------------------------------------- 开始和结束
    def start(self) -> None:
        if not self.sim.ready:
            if not self._revive_sim("没接上"):
                raise JudgeDown(f"没接模拟（{self.sim.status.reason}），也还没有训练数据：编队只问判断模块，这一项做不了")
        self.gd = self.sim.gamedata
        self._started_version = self._version()
        self._refresh_coverage()
        self.relics = {r.id: {"名字": r.name, "系列": self.gd.marks.get(r.mark, ""), "标记": r.mark_count, "星": relic_star(r)}
                       for r in self.gd.relics.values()}
        if self.priors is None:
            mode = self.cfg.get("judge", {}).get("prior_mode", "public")
            if mode in ("mixed", "personal"):
                from longniang_pcr.judge.personal import read
                z = read(self.root, self.sim, self.account, self.difficulty)
                if not z:
                    raise JudgeDown("当前账号或数据版本没有匹配的评分，请先生成账号评分或选择公用评分。")
            if mode == "personal":
                self.priors = Priors(self.gd, self.difficulty, z, {}, account=self.account)
            else:
                self.priors = Priors.load(self.root, self.gd, self.difficulty, self.account)
                if mode == "mixed":
                    for q, scores in z.items():
                        for uid, val in scores.items():
                            table = self.priors.full if self.priors.own(uid) else self.priors.low
                            bucket = table.setdefault(q, {})
                            bucket[uid] = 0.7 * bucket.get(uid, val) + 0.3 * val
            if self.log is not None:
                self.log.event("prior_source", mode=mode, version=self.gd.version)
        self.hello = {"模拟": self.sim.status.state, "国服数据": self.sim.status.cn_version, "难度": self.difficulty,
                      "账号角色": len(self.account.units), "先验": "有" if (self.priors.full or self.priors.low) else "没有（按随便的顺序试）"}
        if self.search_mode in ("onnx_cpu", "onnx_dml"):
            from .nn_client import Candidates
            self.candidates = Candidates(self.root, self.search_mode, self.log)
        self._start_gate()
        if self.background_on:
            self._thread = threading.Thread(target=self._background, name="judge-background", daemon=True)
            self._thread.start()

    def close(self) -> None:
        """收工：停后台、等它退出来，然后放开限速并核对（评审指出的资源竞态：等不到就别动限速，只记一笔）。"""
        self._closed.set()
        self.stop_precompute()
        if self.candidates is not None:
            self.candidates.close()
            self.candidates = None
        alive = False
        if self._thread is not None:
            self._thread.join(timeout=15)
            alive = self._thread.is_alive()
            if alive and self.log is not None:
                self.log.event("judge_close", ok=False, why="后台线程 15 秒还没退出（可能还拿着 _work），先不动限速")
        if self._cgate is not None:
            if alive:
                return                                      # 后台可能还在用模拟程序：把限速留在原地，交给进程退出回收
            rep = self._cgate.close()
            self._cgate = None
            if self.log is not None:
                self.log.event("gate_close", **rep)

    # ---------------------------------------------------------------- 硬闸门：CPU 速率上限 / 每道题的模拟场数
    def _start_gate(self) -> None:
        """把模拟程序关进 Job 对象：后台最多占整机 CPU 的 bg_share，当场答题放开到 fg_share。
        设不上就照原来的样子跑（运行记录里记一笔为什么）。"""
        pid = int(getattr(self.sim.status, "pid", 0) or 0)
        if not pid:
            return
        from longniang_pcr.ops import perf as PF
        # 2026-12-07 评审（neon）指出的优先级倒挂：低档位时 PF.plan(...)[2] 是「空闲」（0x40），比后台的「低于正常」
        # （0x4000）还低，当场答题反而抢不过后台。Windows 的优先级常量不是数值单调的，别拿 min/max 比大小：
        # 中低档在前后台都低于正常优先级，按所选档位限制亲和性和 CPU 速率。
        if self.perf_level:
            ok, note = PF.apply(pid, self.perf_level)
            if not ok and self.log is not None:
                self.log.event("affinity_error", pid=pid, reason=note)
        self._fg_prio = PF.PRIORITY[PF.level_of(self.perf_level)]
        self._bg_prio = PF.BELOW_NORMAL
        self._gate_pid = pid
        gate = PF.Gate(pid)
        if not gate.active:
            if self.log is not None:
                self.log.event("gate", ok=False, why=gate.why, pid=pid)
            return
        self._cgate = gate
        ok, detail = self._gate_mode(False)                 # 先按后台档设一次：设不上就是设不上，不记成成功
        if self.log is not None:
            self.log.event("gate", ok=bool(ok), pid=pid, why="" if ok else detail.get("rate") or detail,
                           background_share=self.bg_share, foreground_share=self.fg_share,
                           background_ratio=self.bg_ratio, max_sims=self.max_sims, background_sims=self.bg_sims,
                           applied=detail)

    def _gate_mode(self, live: bool) -> tuple[bool, dict[str, Any]]:
        """live=True：当场答题，放开；False：后台，压到 bg_share + 低于正常。

        2026-12-07 评审（astra）：以前把 set_rate / set_priority 的返回值丢掉，前台切档失败时带着后台的 10%/30%
        额度答题，日志还显示正常。现在两个调用各自核对，档位变了才记一笔（后台每步都会调用，不能每次都刷）。"""
        gate = self._cgate
        if gate is None:
            return False, {"why": "没有 Job 闸门"}
        ok_rate = gate.set_rate(self.fg_share if live else self.bg_share)
        ok_prio = gate.set_priority(self._fg_prio if live else self._bg_prio)
        detail: dict[str, Any] = {"live": live, "rate": gate.last.get("rate"), "prio": gate.last.get("prio"),
                                  "ok": bool(ok_rate and ok_prio)}
        now = (bool(live), detail["ok"])
        if now != self._gate_last:
            self._gate_last = now
            if self.log is not None:
                self.log.event("gate_mode", **detail)
        return detail["ok"], detail

    def _ensure_gate(self) -> None:
        """模拟程序重启后换了进程号：闸门要跟着重绑，否则新进程完全不受限（评审 neon 第 4 条）。"""
        pid = int(getattr(self.sim.status, "pid", 0) or 0)
        if not pid or pid == getattr(self, "_gate_pid", 0):
            return
        old, self._cgate, self._gate_pid = self._cgate, None, 0
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
            if self.log is not None:
                self.log.event("gate_rebind", old_pid=getattr(old, "pid", 0), new_pid=pid)
        self._start_gate()
        self._gate_mode(False)

    def _sim_cap(self, battles: int | None) -> None:
        """这道题最多真算多少场（模拟那边的闸门，见 Simulator.cap）。"""
        f = getattr(self.sim, "cap", None)
        if f is not None:
            try:
                f(battles)
            except Exception:  # noqa: BLE001 —— 闸门设不上照常跑
                pass

    # ---------------------------------------------------------------- 查表
    def lineup_quest(self, area: int, key: str) -> int | None:
        """本机国服五人阵容模板。按敌方队列核对，避免将同名的二人组合误当成五人组合。"""
        expected = {
            "lineup_heal": ("持盾哥布林", "纯的暗影", "凯露（新年）的暗影", "淘气恶魔", "治愈·遗物"),
            "lineup_curse": ("野性角鹿", "淘气豆狸", "流夏的暗影", "望的暗影", "诅咒·遗物"),
            "lineup_bomb": ("野性角鹿", "纯的暗影", "爆炸·遗物", "寒冰雏鸟", "栞（魔法少女）的暗影"),
        }.get(key)
        if not expected or not self.gd or self.difficulty != 5 or area not in (2,3,4,5):
            return None
        found = [q.id for q in self.gd.quests_for("extreme", area, self.difficulty)
                 if tuple(e.name for e in q.enemies) == expected]
        return found[0] if len(found) == 1 else None

    def quest_of(self, kind: str, area: int, enemy: str | None) -> int | None:
        """画面上认出来的敌人 → 这一层、这个难度会出现的关卡编号。普通战斗、认不出来、对不上都返回 None（用通用队）。"""
        if kind == "normal" or not enemy or self.gd is None:
            return None
        name = ENEMY_ALIASES.get(enemy, enemy)
        quests = self.gd.quests_for(kind, area, self.difficulty)
        main = [q for q in quests if q.main.name == name]
        if len(main) == 1:
            return main[0].id
        anyone = [q for q in quests if any(e.name == name for e in q.enemies)]
        if len(anyone) == 1:
            return anyone[0].id
        if main or anyone:
            return None                                 # 好几关都有它：认不准，按通用队
        names = sorted({e.name for q in quests for e in q.enemies})
        close = difflib.get_close_matches(name, names, n=1, cutoff=NAME_CUTOFF)
        return self.quest_of(kind, area, close[0]) if close and close[0] != name else None

    def boss_name(self, text: str) -> str | None:
        names = sorted({q.main.name for q in self.gd.quests.values() if q.kind == "boss"}) if self.gd else []
        close = difflib.get_close_matches(str(text or ""), names, n=1, cutoff=NAME_CUTOFF)
        return close[0] if close else None

    def relic_of(self, text: str) -> int | None:
        by_name = {v["名字"]: k for k, v in self.relics.items()}
        close = difflib.get_close_matches(str(text or ""), list(by_name), n=1, cutoff=NAME_CUTOFF)
        return by_name[close[0]] if close else None

    def unit_of(self, text: str) -> int | None:
        by_name = {v: k for k, v in self.units.items()}
        close = difflib.get_close_matches(str(text or ""), list(by_name), n=1, cutoff=NAME_CUTOFF)
        return by_name[close[0]] if close else None

    def guild(self, name: str) -> Any:
        """公会名（流程里的标准名，例「王宫骑士团」）→ 游戏资料里的公会（「王宫骑士团（NIGHTMARE）」）。"""
        if self.gd is None:
            return None
        bare = re.sub(r"（.*?）|\(.*?\)", "", str(name or ""))
        for g in self.gd.guilds.values():
            if re.sub(r"（.*?）|\(.*?\)", "", g.name) == bare:
                return g
        return None

    def guild_relics(self, guild: str, extra: bool) -> list[int]:
        g = self.guild(guild)
        return [] if g is None else [g.start_relic] + ([g.add_relic] if extra else [])

    # ---------------------------------------------------------------- 状态
    def _refresh_coverage(self):
        blocked = self.sim.deferred_for(self.account) if hasattr(self.sim, "deferred_for") else ()
        self.coverage = UnitCoverage.read(self.gd, self.account, blocked)
        self._skipped.clear()
        self.units = {u: name for u, name in self.coverage.names.items() if u in self.coverage.usable}
        self._coverage_pid = getattr(self.sim.status, "pid", None)

    def available(self, u: int, borrowed: bool = False) -> bool:
        if self.coverage is None or self._coverage_pid != getattr(self.sim.status, "pid", None):
            self._refresh_coverage()
        return self.coverage.allows(u, borrowed)

    def usable_roster(self, s: Any, roster: Iterable[int] | None = None) -> list[int]:
        """保留游戏中实际加入的人数，选队、预测和遗物模拟只传能构造练度的人。"""
        lent = set(getattr(s, "borrowed", ()) or ())
        result = []
        for uid in s.roster if roster is None else roster:
            borrowed = uid in lent
            if self.available(uid, borrowed):
                result.append(uid)
            elif self.log is not None and (uid, borrowed) not in self._skipped:
                self._skipped.add((uid, borrowed))
                reason = self.coverage.reason(uid, borrowed)
                self.log.event("unit_deferred", unit=uid, borrowed=borrowed, reason=reason)
                if hasattr(self.log, "say"):
                    self.log.say(f"      {reason}，本次不派上场，其余人继续选队。")
        return result

    def _pool(self, owned, opt, roster):
        return tuple(u for u in P.pool(self.gd, owned, opt, roster) if self.available(u))

    def situation(self, s: Any, roster: Iterable[int] | None = None) -> Situation:
        relics = [r for r in s.relics if isinstance(r, int)]
        coins = s.hud.coins if getattr(s.hud, "coins", None) is not None else self.start_coins
        selected = self.usable_roster(s, roster)
        lent = set(getattr(s, "borrowed", None) or ()) & set(selected)
        if self.priors is not None:
            self.priors.set_lent(lent)
        return Situation.of(selected, relics, coins, self.difficulty, lent)

    def _same_squad(self, a: Situation | None, b: Situation | None) -> bool:
        """两个局面是不是「同一套阵容、同一批遗物、同一难度、同一批借来的角色」。金币不参与比较（见文件头那段）。
        2026-12-11：提前算首领原来是拿 spec 里的 Situation 整体比（含金币），金币一变就整道重开；
        实测一局在首领前重开了 5 次（285 场 / 41 秒、359 场 / 47 秒、366 场 / 47 秒全白跑），
        打首领时只能拿 7.8 秒的快速判断顶着。金币只影响「普攻强化」这一类遗物（金币 × 0.01 加成），
        同一队打同一只首领、金币取 405 / 4,000 / 8,715 三种，结果几乎不变，所以金币干脆不参与比较。"""
        if a is None or b is None:
            return False
        return (tuple(a.roster) == tuple(b.roster) and tuple(a.relics) == tuple(b.relics)
                and int(a.difficulty) == int(b.difficulty)
                and tuple(getattr(a, "borrowed", ()) or ()) == tuple(getattr(b, "borrowed", ()) or ()))

    def _quest_info(self, ids: Iterable[int]) -> dict[int, QuestInfo]:
        return {q: QuestInfo(q, self.gd.quests[q].kind == "boss", sum(e.hp for e in self.gd.quests[q].enemies)) for q in ids}

    def _hardest(self, ids: list[int], n: int) -> list[int]:
        """敌人血量合计最多的几关（通用队先在这几关上找）。"""
        return sorted(ids, key=lambda q: -sum(e.hp for e in self.gd.quests[q].enemies))[:n]

    def _boss_target(self, s: Any) -> list[int]:
        """接下来要打的首领：区域 1～3 是区域 3 首领，之后是最终首领。开局看过是谁就只算它，没看过就算这一层会出现的全部 5 个。"""
        area = 3 if s.area <= 3 else 5
        name = (s.bosses or [None, None])[0 if area == 3 else 1]
        q = self.quest_of("boss", area, name) if name else None
        return [q] if q else [x.id for x in self.gd.quests_for("boss", area, self.difficulty)]

    def _version(self):
        st = self.sim.status
        return (getattr(st, "program", ""), tuple(sorted(getattr(st, "data_versions", ()))), st.cn_version)

    def _check_version(self):
        if self.sim.ready and hasattr(self, "_started_version") and self._version() != self._started_version:
            raise JudgeDown("战斗程序或数据库在本局中发生变化，已停止使用旧评分和预计算结果。请重新开始任务。")
        if self.sim.ready and getattr(self, "coverage", None) is not None and hasattr(self.sim, "deferred_for"):
            if self.coverage.incompatible != frozenset(self.sim.deferred_for(self.account)):
                self._refresh_coverage()

    def _ready(self) -> None:
        self._check_version()
        if self.gd is None:
            raise JudgeDown("判断模块还没启动")

    def _revive_sim(self, why: str = "没在运行") -> bool:
        """模拟程序掉线了（进程没了 / 连接被拒 / 一直不回答）：自动换一个新的并热身，返回 True = 现在能用了。
        只在拿着 _work（没人在用模拟程序）时调用：这时重开不会和后台批次抢同一个进程。
        2026-12-22：以前掉线直接 JudgeDown 判整轮停下；现在先自己救一次，救不回来才停。"""
        sim = getattr(self, "sim", None)
        fn = getattr(sim, "revive", None)
        if sim is None or fn is None:
            return False
        try:
            ok = bool(fn(self.account, self.difficulty, why))
        except Exception as e:  # noqa: BLE001 —— 救不回来按原来的路子报
            ok = False
            if self.log is not None:
                self.log.event("sim_revive", ok=False, why=why, error=str(e)[:300])
            return False
        ok = ok and bool(sim.ready)
        self._check_version()
        if self.log is not None:
            self.log.event("sim_revive", ok=ok, why=why, port=sim.status.port, revives=getattr(sim, "revives", 0),
                           reason=str(getattr(sim.status, "reason", ""))[:200])
        return ok

    def heal_sim(self) -> str:
        """模拟程序变钝了（同一批的单场耗时是平时的几十倍，见 sim/simulator.py 的 HEAL_*）：挑一个没人用它的时候
        换一个新的，再热身一遍。返回一句话（换了就说，没换返回 ""）。调用方：迷宫小循环每走一步问一次。"""
        sim = getattr(self, "sim", None)
        if sim is None or not getattr(sim, "needs_heal", False) or not sim.ready:
            return ""
        if not self._work.acquire(timeout=1.0):
            return ""                                    # 后台正在算：这一轮别抢，下一轮再说
        try:
            if not getattr(sim, "needs_heal", False):
                return ""
            ratio = sim.slow_ratio()
            why = f"上一批单场耗时是平时的 {ratio:.0f} 倍" if ratio else "上一批算得特别慢"
            ok = sim.restart(why)
            if not ok:
                ok = sim.start()                          # 换新的时候没起来（网络抖动这种）：再试一次
            if not ok:
                self.log.event("sim_heal", ok=False, why=why, reason=str(sim.status.reason)[:300])
                return f"模拟程序{why}，想换一个新的没换成（{sim.status.reason}）：这一局先接着用缓存和训练数据"
            self._check_version()
            self._ensure_gate()
            try:
                sim.warm_up(self.account, self.difficulty)
            except Exception as e:  # noqa: BLE001 —— 热身没成不挡着接着打（真用到那个角色时模拟程序会现下）
                self.log.event("sim_heal", ok=True, warm=False, why=why, reason=str(e)[:200])
                return f"模拟程序{why}，换了一个新的（端口 {sim.status.port}），热身没成：{str(e)[:80]}"
            self._check_version()
            self.log.event("sim_heal", ok=True, warm=True, why=why, port=sim.status.port, ratio=ratio)
            return f"模拟程序{why}，换了一个新的（端口 {sim.status.port}，热身好了）"
        finally:
            self._work.release()

    def _limit(self, what: str) -> float:
        return float(self.limits.get(what, 5))

    def _budget(self, what: str, t0: float) -> Budget:
        lim = self._limit(what) * TIME_SAFETY
        if self.max_wall and self.max_wall < lim:
            lim = self.max_wall
        return Budget(deadline=t0 + lim)

    def _live(self) -> "_Live":
        return _Live(self)

    def _ev(self, sit: Situation, quests: Iterable[int]) -> Evaluator:
        """同一局此刻的状态、同一组关卡共用一份记账（后台提前算的、上一次问的都在里面，不重算）。"""
        key = (sit, tuple(quests))
        ev = self.evs.get(key)
        if ev is None:
            if len(self.evs) > 40:
                self.evs.clear()
            ev = self.evs[key] = Evaluator(self.sim, self.account, sit, self._quest_info(quests), chunk=96)
        return ev

    # ---------------------------------------------------------------- 先验
    def _prior(self, quests: Iterable[int], w: float = 0.0) -> dict[int, float]:
        """几关的先验取平均（w：强队常客分的权重）。没有训练数据时都是 −1（按名单顺序试）。"""
        qs = list(quests)
        if self.priors is None or not qs:
            return {}
        acc: dict[int, float] = {}
        for q in qs:
            for u, v in (self.priors.mix(q, w) if w else self.priors.unit(q)).items():
                acc[u] = acc.get(u, 0.0) + v / len(qs)
        return acc

    def _good_teams(self, sit: Situation, size: int) -> list[Team]:
        """训练里可以多给几个起点队（TrainJudge 用）。"""
        return []

    def _openings(self, sit: Situation, quests: list[int], size: int) -> list[Team]:
        out: list[Team] = []
        if self.priors is not None:
            for q in quests[:2]:
                out += self.priors.openings(q, sit.roster, size)
        out += self._good_teams(sit, size)
        return [t for t in dict.fromkeys(norm(t) for t in out) if len(t) == size and set(t) <= set(sit.roster)][:16]

    # ---------------------------------------------------------------- 开局
    def opening(self, guild: str, coins: int, only: Iterable[int] | None = None, extra: Any = None) -> TeamAnswer:
        """开局选哪三个人：3 人打第 1 层全部普通战斗，比平均用时（输了的场按 90 秒 + 30 秒 × 剩余血量）。
        候选 = 名单上认出来的人里去掉不能开局的公主庆典（fes）角色（游戏自己的表）。extra：带不带公会的追加遗物（None = 看阿尔法强化第 31 个节点）。"""
        self._ready()
        t0 = time.time()
        fes = O.fes_of(self.gd)
        cands = sorted({u for u in (only or []) if self.available(u) and u not in fes})
        if len(cands) < 3:
            return TeamAnswer([], reason=f"名单上有练度且能开局的只有 {len(cands)} 人，至少需要 3 人，请核对国服数据和账号练度", seconds=0.0)
        g = self.guild(guild) or _NoGuild()
        quests = O.normals_of(self.gd, self.difficulty)
        add = None if extra is None else bool(extra)
        prior = self._prior([quests[i] for i in range(0, len(quests), 3)])
        order = (self.priors.extra.get("quick_order") if self.priors is not None else None) or None
        with self._live():
            bench = O.Bench(self.sim, self.account, self.gd, g, self.difficulty, quests, add=add, members=cands, coins=coins,
                            blocked=self.coverage.deferred)
            res = O.quick_guild(bench, self._budget("开局", t0), prior, order, _stable("opening", guild, tuple(cands)))
        if not res.rows:
            return TeamAnswer([], reason="一组都没算出来", sims=res.battles, seconds=round(time.time() - t0, 2))
        r = res.rows[0]
        n = r["compared_on"] if "compared_on" in r else r["battles"]
        pred = {"赢": r["wins"] >= r["battles"] > 0, "用时秒": r["avg"], "最慢一场": r["slowest"], "赢几场": f"{r['wins']}/{r['battles']}"}
        with_ = f"（加上开局就加入的{self.units.get(bench.extra[0], bench.extra[0])}）" if bench.extra else ""
        reason = (f"三个人{with_}打第一层普通战斗：平均 {r['avg']} 秒（输了的场按 90 秒 + 剩下的血算），比了 {n} 场；" + "；".join(res.notes))
        return TeamAnswer([list(r["team"])], names=[[self.units.get(u, str(u)) for u in r["team"]]], predicted=pred, sims=res.battles,
                          reason=reason, seconds=round(time.time() - t0, 2))

    # ---------------------------------------------------------------- 这一仗派谁
    def _fight_quests(self, s: Any) -> tuple[list[int], bool]:
        f = s.fight
        kind = f.kind or "normal"
        if f.quest:
            return [int(f.quest)], False
        if kind == "boss":
            return [x.id for x in self.gd.quests_for("boss", s.area, self.difficulty)], True
        allq = [q.id for q in self.gd.quests_for(kind, s.area, self.difficulty)]
        return allq, True

    def team(self, s: Any, single: bool = False) -> TeamAnswer:
        """这一仗派谁。f.quest 是 None（普通战斗、认不出是哪一关）时给这一层的通用队。首领战可以派几队接力（single = 只许一队）。"""
        self._ready()
        t0 = time.time()
        f = s.fight
        if any(not isinstance(r, int) for r in s.relics):
            return TeamAnswer([], reason="遗物清单里有没读出编号的：遗物必须拿到编号才能发请求，不猜", seconds=0.0)
        if not s.roster:
            return TeamAnswer([], reason="名单是空的", seconds=0.0)
        kind = f.kind or "normal"
        what = BATTLE_CN.get(kind, "普通战斗")
        quests, generic = self._fight_quests(s)
        if not quests:
            return TeamAnswer([], reason=f"第 {s.area} 层、难度 {self.difficulty} 的{what}在游戏资料里一关都没有", seconds=0.0)
        lost = [norm(t) for t in (f.lost or []) if t]
        sit = self.situation(s)
        if not sit.roster:
            return TeamAnswer([], reason="名单上的角色都缺少可用练度，请核对国服数据库与当前账号。", seconds=0.0)
        boss = kind == "boss" and not generic and not single and self.boss_teams > 1
        if lost:                                 # 打输了重打：用战斗时在后台跑的正常判断（算完了用结果，没算完用目前最好的）
            ans = self._retry_answer(sit, quests, generic, lost, boss, t0)
            if ans is not None:
                return ans
        budget = self._budget(what, t0)
        with self._live():
            extra: list[Team] = []
            lead = ""
            if kind == "boss" and not generic and not lost:     # 进入这一层以后后台提前算过这只首领：拿来用（同时停掉它）
                pre = self._pre_take(int(quests[0]))
                if pre is not None:
                    ans = self._pre_answer(sit, quests, boss, pre, t0)
                    if ans is not None:
                        return ans
                    extra, lead = self._pre_best(pre), self._pre_lead(pre, sit)
            if boss:
                return self._boss(sit, quests[0], lost, budget, t0, extra=extra, lead=lead)
            return self._one(sit, quests, generic, lost, budget, t0, extra=extra, lead=lead,
                             expected=self._score_search(s) and not lost and not sit.borrowed
                             and len(sit.roster) == len(s.roster) and len(sit.roster) >= 7)

    def _one(self, sit: Situation, allq: list[int], generic: bool, lost: list[Team], budget: Budget, t0: float,
             extra: list[Team] | None = None, lead: str = "", expected: bool = False) -> TeamAnswer:
        quests = self._hardest(allq, SCREEN_QUESTS) if generic and len(allq) > SCREEN_QUESTS else list(allq)
        ev = self._ev(sit, quests)
        size = min(5, len(sit.roster))
        prior = self._prior(quests)
        finals = max(self.verify_top, SPEED_FINALS) if S.is_speed() else self.verify_top
        starts = list(extra or []) + self._openings(sit, quests, size)
        seed = _stable(tuple(quests), sit.roster, sit.relics)
        if (self.search_mode != "standard" and not lost and len(sit.roster) >= 7 and quests
                and not sit.borrowed and not extra and sit.difficulty == 5):
            first_q = self.gd.quests[quests[0]]
            normal = generic and first_q.kind == "normal"
            exact = not generic and len(quests) == 1 and first_q.kind == "extreme"
            if normal or exact:
                from .preview import trial
                use_model = exact and self.search_mode in ("onnx_cpu", "onnx_dml") and self.candidates is not None
                ranked = self.candidates.rank(sit, first_q, seed) if use_model else []
                # 未知角色、已变更的关卡、模型未就绪或异常时，保留完整的原搜索。
                if normal or ranked or self.search_mode == "economy":
                    end = budget.deadline
                    if end:
                        end = time.time() + max(0., end-time.time()) * .72
                    best = trial(ev, quests, sit.roster, prior, starts, seed, ranked=ranked,
                                 generic=generic, deadline=end)
                    if best:
                        if ranked:
                            from .nn_client import provider_name
                            method = f"ONNX 筛选与模拟复核（{provider_name(self.candidates.status)}）"
                        else:
                            method = "快速搜索与模拟复核"
                        answer = self._one_answer(sit, allq, quests, generic, best, ev, budget.deadline or 0.,
                                                  t0, lead=lead, method=method)
                        if answer.predicted["胜率"] == 1.0 and (not generic or answer.predicted.get("全关复核")):
                            return answer
        hold = len(quests) * (len(SEEDS) - 1) * min(2, finals) + max(0, len(allq) - len(quests))
        sh, fin = quick_one(ev, quests, sit.roster, size, budget, prior, openings=starts,
                            rng_seed=seed, exclude=lost, finals=finals, hold_sims=hold,
                            reserve=.20 if generic else .10)
        if not fin and not sh.ranked() and budget.deadline is not None:      # 一场都没算出来（模拟程序第一次读资源）：等到第一个结果
            _, fin = quick_one(ev, quests, sit.roster, size, Budget(deadline=time.time() + GRACE, max_teams=1),
                               prior, exclude=lost, finals=1)
        if not fin:
            # 预算已用完且没有完整结果时，明确标注按评分选队。
            # 这里只按先验排一队出来顶上（没模拟过），并在 reason/method 里写明，方便运行记录里认出来。
            out_of_budget = self._out_of_budget(ev)
            if out_of_budget:
                fb = self._fallback_team(sit, prior, lost, size)
                if fb:
                    return TeamAnswer([list(fb)], names=[[self.units.get(u, str(u)) for u in fb]],
                                      predicted={"赢": None, "胜率": None, "用时秒": "？", "打掉比例": None},
                                      sims=ev.sims, reason="模拟场数用完了，按先验给（这一队没真打过）", generic=generic,
                                      seconds=round(time.time() - t0, 2), method="先验兜底（预算用完）")
            return TeamAnswer([], reason="名单里凑不出没输过的队" if lost else "名单里凑不出能上场的队", sims=ev.sims,
                              seconds=round(time.time() - t0, 2), generic=generic)
        best = S.verified_fastest(fin, quests, ev.memo) if expected and S.is_speed() else fin[0]
        if best is not fin[0]:
            lead += "同关复核全部通过，改选平均用时更短的队。"
        return self._one_answer(sit, allq, quests, generic, best, ev, budget.deadline or 0.0, t0, lead=lead)

    def _out_of_budget(self, ev: Evaluator) -> bool:
        """这一步的模拟场数是不是已经用完了（闸门剩余为 0，或者按这题的上限看已经到顶）。"""
        try:
            left = self.sim.cap_left()
        except Exception:  # noqa: BLE001
            left = None
        if left is not None and left <= 0:
            return True
        return bool(self.max_sims and ev.sims >= self.max_sims)

    def _fallback_team(self, sit: Situation, prior: Any, lost: list[Team], size: int) -> tuple[int, ...] | None:
        """按先验从名单里排一队（不模拟）。只在预算真的用完时才用：宁可给一队「大概能打」的，也别交白卷。"""
        if size <= 0 or len(sit.roster) < size:
            return None
        bad = {tuple(sorted(t)) for t in lost}
        order = sorted(sit.roster, key=lambda u: (-_prior_of(prior, u), u))
        head = order[: min(len(order), size + len(bad) + 2)]
        for drop in range(max(1, len(head) - size + 1)):
            t = tuple(sorted(head[drop:drop + size]))
            if len(t) == size and t not in bad:
                return t
        return None

    def _one_answer(self, sit: Situation, allq: list[int], quests: list[int], generic: bool, best: Any, ev: Evaluator,
                    deadline: float, t0: float, lead: str = "", method: str = "快速判断") -> TeamAnswer:
        """记录实际验证数。通用队时间够时再拿这一层全部关卡验证一遍。"""
        checked = False
        if generic and len(allq) > len(quests) and time.time() < deadline:     # 时间够：拿这一层全部关卡验一遍（第一个种子）
            wide = self._ev(sit, allq)
            # 已经精算过的关卡直接沿用，避免重复请求，也给整层复核正确计数。
            for q in quests:
                key = (best.team, q, SEEDS[0])
                if key in ev.memo and key not in wide.memo:
                    wide.memo[key] = ev.memo[key]
                    wide.count[best.team] = wide.count.get(best.team, 0) + 1
                    wide.version += 1
            before = wide.sims
            wide.run(wide.need([best.team], allq, SEEDS[:1]), deadline)
            ev.sims += wide.sims - before
            if all(wide.memo.get((best.team, q, SEEDS[0])) and wide.memo[best.team, q, SEEDS[0]].ok for q in allq):
                checked = True
                sc = wide.score(best.team, allq, SEEDS[:1])
                best = _replace_win(best, min(best.win, sc.win))
        n = best.seeds
        where = (f"这一层 {len(allq)} 关里最难的 {len(quests)} 关上找的，{'全部关卡也验过了' if checked else '全部关卡没来得及验'}"
                 if generic and len(allq) > len(quests) else f"{len(quests)} 关" if len(quests) > 1 else "这一关")
        pred = {"赢": best.win >= 0.5, "胜率": round(best.win, 2), "验证数": n, "用时秒": best.seconds if best.seconds is not None else "？",
                "打掉比例": round(best.share, 3)}
        if generic:
            pred["全关复核"] = checked or len(allq) == len(quests)
        reason = lead + (f"模拟通过率 {best.win:.0%}，入选队在筛选关各验证了至少 {n} 个种子（{where}）" if best.win > 0
                         else f"按模拟打不过：最接近的一队打掉 {best.share * 100:.0f}%（{where}）")
        if not generic and len(quests) == 1 and ev.quests[quests[0]].boss:
            reason = self._warn_boss(quests[0], pred, reason)
        return TeamAnswer([list(best.team)], names=[[self.units.get(u, str(u)) for u in best.team]], predicted=pred, sims=ev.sims,
                          reason=reason, generic=generic, seconds=round(time.time() - t0, 2), method=method)

    def _warn_boss(self, quest: int, pred: dict, reason: str) -> str:
        """单队和接力共用同一份历史。每场写入复盘，同一局的文字提示只说一次。"""
        if not pred.get("赢") or not self.miss.risky(quest):
            return reason
        pred["失信"] = self.miss.times(quest)
        note = self.miss.warn(quest)
        if not note:
            return reason
        if self.log is not None:
            self.log.event("boss_miss_warn", quest=quest, times=pred["失信"], 预计=dict(pred), note=note)
        return f"{reason}。{note}"

    def _boss(self, sit: Situation, quest: int, lost: list[Team], budget: Budget, t0: float,
              extra: list[Team] | None = None, lead: str = "") -> TeamAnswer:
        """首领战：先只编 1 队（比用时=竞速）；一队打不死才改按最多 boss_teams 队接力（比总时间）。
        一队打死（比用时）> 接力打死（比总时间）> 打不死（比打掉多少）。"""
        ev = self._ev(sit, [quest])
        prior = self._prior([quest])
        opens = list(extra or []) + self._openings(sit, [quest], 5)
        seed = _stable(quest, sit.roster, sit.relics)
        k1 = 1 if self.boss_one_team else self.boss_teams
        plan = B.quick_boss(ev, quest, sit.roster, budget, prior, k=k1, openings=opens, rng_seed=seed, exclude=lost)
        if self.boss_one_team and self.boss_teams > 1 and not (plan is not None and plan.kill) and not budget.done():
            relay = B.quick_boss(ev, quest, sit.roster, budget, prior, k=self.boss_teams, openings=opens,
                                 rng_seed=seed, exclude=lost)
            if relay is not None and relay.teams and (plan is None or not plan.teams or relay.key() < plan.key()):
                plan = relay
                lead += f"一队打不死，改按最多 {self.boss_teams} 队接力算："
        return self._boss_answer(ev, quest, plan, lost, t0, lead=lead)

    def _boss_answer(self, ev: Evaluator, quest: int, plan: Any, lost: list[Team], t0: float, lead: str = "",
                     method: str = "快速判断") -> TeamAnswer:
        """首领战的回答：plan 是 boss.Plan（几队接力）。一队打得死时从打过的队里配保险队。"""
        if plan is None or not plan.teams:
            return TeamAnswer([], reason="名单里凑不出没输过的队" if lost else "名单里凑不出能上场的队", sims=ev.sims,
                              seconds=round(time.time() - t0, 2))
        book = B.BossBook(ev, quest)
        teams = [list(t) for t in plan.teams]
        hp = plan.hp
        spare = 0
        n = len(SEEDS)
        if plan.one_kill:
            sc = ev.score(plan.teams[0], [quest], SEEDS)
            n = sc.seeds
            used = set(plan.teams[0])
            # 一队就把 5 个种子全打赢了：不再配保险队。多配一队要在画面上再点 5 张卡、来回切三遍页签、
            # 还要倒着装一遍特别装备，一次多花 20～40 秒；真输了重打的时候 prepare_retry 会算接力队，
            # 那时候再配也不迟（2026-12-08 用户定：能一队通关就别组 2、3 队）。
            # boss_one_team（默认）：一队打死就收工，不配保险队——多配一队要多花 20~40 秒点卡；
            # 真打输了重打时 full_boss 会算接力队，那时候再配。
            spare_cap = 0 if (sc.win >= SEED_CERTAIN or self.boss_one_team) else self.boss_teams - 1
            for _i in range(spare_cap):                           # 一队打得死但没赢满种子：从打过的队里配保险队（不再多模拟）
                spare_t = max((t for t in book.teams() if not set(t) & used and t not in lost and book.damage(t) > 0),
                              key=lambda t: (book.damage(t), t), default=None)
                if spare_t is None:
                    break
                teams.append(list(spare_t))
                used |= set(spare_t)
                spare += 1
            pred = {"赢": True, "胜率": round(sc.win, 2), "验证数": n, "用时秒": plan.total_seconds, "打掉比例": 1.0}
            reason = (f"按模拟第 1 队就能打死（{n} 个种子里赢 {round(sc.win * n)} 次）"
                      + ("；一队就够了，没再配保险队（真输了重打时再配）" if spare_cap == 0
                         else (f"；另配了 {spare} 队保险队" if spare else "")))
        else:
            cut = len(plan.teams)
            acc = 0.0
            for i, d in enumerate(plan.damages):
                acc += d
                if hp and acc >= B.need_hp(hp, i + 1):
                    cut = i + 1
                    break
            spare = len(plan.teams) - cut if plan.relay_kill else 0
            parts = "、".join(f"第 {i + 1} 队 {d / hp * 100:.0f}%" for i, d in enumerate(plan.damages)) if hp else ""
            pred = {"赢": plan.kill, "胜率": 0.0, "用时秒": plan.total_seconds if plan.kill else "？", "打掉比例": round(plan.share, 3),
                    "接力": len(plan.teams) > 1, "余量": round(plan.margin, 3)}
            if len(plan.teams) > 1:
                reason = ((f"按模拟几队接力能打死" if plan.kill else "按模拟几队接力也打不死")
                          + f"（近似：每队单独算打掉主敌人多少血再加起来，合计要多出 {B.RELAY_MARGIN:.0%} 才算打死）：{parts}"
                          + (f"；最后 {spare} 队是保险队" if spare else ""))
            else:
                reason = f"按模拟打不过：最接近的一队打掉 {plan.share * 100:.0f}%"
        # 模拟判赢、真打却输过的首领（见 judge/misses.py）：这次判定再乐观，也只当参考，日志里说明白
        reason = self._warn_boss(quest, pred, reason)
        return TeamAnswer(teams, names=[[self.units.get(u, str(u)) for u in t] for t in teams], predicted=pred, sims=ev.sims,
                          reason=lead + reason, seconds=round(time.time() - t0, 2), spare=spare, method=method)

    @staticmethod
    def fast_candidate(f: Any) -> bool:
        pred = getattr(f, "predicted", None) or {}
        seconds = pred.get("用时秒")
        return (f.kind in ("normal", "extreme") and not f.attempt and not f.lost
                and pred.get("赢") is True and pred.get("胜率") == 1.0 and pred.get("全关复核") is not False
                and isinstance(seconds, (int, float)) and 0 < seconds <= 40)

    @staticmethod
    def fast_win(f: Any) -> bool:
        return Judge.fast_candidate(f) and (getattr(f, "predicted", None) or {}).get("验证数") == len(SEEDS)

    def prepare_retry(self, s: Any, single: bool = False) -> bool:
        """战斗开始时：趁打的这段时间，后台接着找「万一输了换哪一队」（把这一次上的队也当成输过的）。"""
        if not self.background_on or self.gd is None or not self.sim.ready or s.fight is None or not s.roster:
            return False
        if any(not isinstance(r, int) for r in s.relics):
            return False
        f = s.fight
        kind = f.kind or "normal"
        if self.retry_policy == "adaptive" and self.fast_win(f):
            if self.log is not None:
                self.log.event("retry_skipped", battle=kind, predicted=f.predicted)
            return False
        if kind == "boss" and not f.quest:
            return False
        quests, generic = self._fight_quests(s)
        lost = tuple(sorted({norm(t) for t in list(f.lost or []) + list(f.teams or []) if t}))
        boss = kind == "boss" and not generic and not single and self.boss_teams > 1
        sit = self.situation(s)
        if not sit.roster:
            return False
        spec = ("full_boss" if boss else "full_one", sit, tuple(quests), generic, lost)
        with self._queue_lock:                   # 同一场又打了一次（输过的队多了一支）：上一次的那道作废，算过的都在记账里，接着用
            for old in [j for j in self._queue if j[0].startswith("full") and j[1:4] == spec[1:4] and j != spec]:
                self._queue.remove(old)
                if old in self._full:
                    self._full[old].cancel = True
        if len(self._full) > 60:
            self._full = {k: v for k, v in self._full.items() if not v.cancel}
        self._full.setdefault(spec, _Full(spec))
        self._submit([spec], front=True)
        if self.log is not None:
            self.log.event("full_start", what=spec[0], quests=list(quests), lost=len(lost), roster=len(spec[1].roster))
        return True

    def drop_retry(self) -> None:
        """这一场打赢了：战斗时在后台跑的正常判断不用再算了（提前算首领的那道不动：2026-12-04 真机，普通战一打赢它就被一起停掉、从头再算）。"""
        with self._queue_lock:
            for j in [j for j in self._queue if j[0].startswith("full")]:
                self._queue.remove(j)
        for k, st in self._full.items():
            if k[0].startswith("full"):
                st.cancel = True

    def _retry_answer(self, sit: Situation, quests: list[int], generic: bool, lost: list[Team], boss: bool, t0: float) -> TeamAnswer | None:
        """打输了重打：战斗时在后台跑的那道正常判断。算完了用它的结果；没算完先用它目前找到的最好的（重打时接着算）。
        后台没跑过这道题（接手的一局、模拟程序不在）：返回 None，照旧快速判断。"""
        spec = ("full_boss" if boss else "full_one", sit, tuple(quests), generic, tuple(sorted({norm(t) for t in lost})))
        st = self._full.get(spec)
        if st is None or st.cancel:
            return None
        took = f"比了 {st.sims} 场、算了 {st.seconds:.0f} 秒"
        with self._live():
            if boss:
                ev = self._ev(sit, [quests[0]])
                plan = st.result if st.done else None
                if plan is None:
                    book = B.BossBook(ev, quests[0])
                    bad = {norm(t) for t in lost}
                    plan = B._final(book, B._choose(book, [t for t in book.teams() if t not in bad], self.boss_teams), Budget(), self.boss_teams, bad)
                if plan is None or not plan.teams:
                    return None
                if st.done:
                    return self._boss_answer(ev, quests[0], plan, lost, t0, lead=f"正常判断算完了（战斗时在后台算的：{took}）：",
                                             method="正常判断（算完了）")
                return self._boss_answer(ev, quests[0], plan, lost, t0, lead=f"正常判断还没算完（{took}），先用它目前最好的方案打，打的时候接着算：",
                                         method="正常判断（还没算完，用目前最好的）")
            qs = self._hardest(quests, SCREEN_QUESTS) if generic and len(quests) > SCREEN_QUESTS else list(quests)
            ev = self._ev(sit, qs)
            size = min(5, len(sit.roster))
            fin = st.result if st.done else None
            if not fin:
                fin = _Shooter(ev, qs, Budget()).finals(3, budget_check=False, within=sit.roster, size=size, exclude=lost)
            if not fin:
                return None
            if st.done:
                return self._one_answer(sit, list(quests), qs, generic, fin[0], ev, time.time() + 2.0, t0,
                                        lead=f"正常判断算完了（战斗时在后台算的：{took}）：", method="正常判断（算完了）")
            return self._one_answer(sit, list(quests), qs, generic, fin[0], ev, time.time() + 2.0, t0,
                                    lead=f"正常判断还没算完（{took}），先用它目前最好的这队打，打的时候接着算：",
                                    method="正常判断（还没算完，用目前最好的）")

    # ---------------------------------------------------------------- 选遗物、招人、印记、事件
    def _score_search(self, s: Any) -> bool:
        return (self.score_mode in ("steady", "record") and self.difficulty == 5
                and self.search_mode == "standard" and self.objective == "speed"
                and getattr(s, "guild", "") == "咲恋救济院"
                and not getattr(s, "took_over", False) and not getattr(s, "unknown_joins", 0)
                and not getattr(s, "history_unseen", False))

    def _ctx(self, s: Any, quick: bool = True) -> C.Ctx:
        """选择题的现场：要看的关 = 首领（区域 1～3 看三层首领，之后看最终首领；开局看过是谁就只看它，没看过快速判断只看前 2 只）
        + 这一层的极难随机 3 场。"""
        area = max(1, min(5, int(s.area or 1)))
        bq = self._boss_target(s)
        known = bq[0] if len(bq) == 1 else None
        rng = random.Random(_stable("targets", tuple(self.usable_roster(s)), area))
        targets = C.targets_for(self.gd, area, self.difficulty, known, rng, 3, None if known or not quick else 2)
        if not known:
            want = set(bq)
            targets = [t for t in targets if not self.gd.quests[t[0]].kind == "boss" or t[0] in want] or targets
        pri = (lambda q: self.priors.mix(q, CHOICE_BASE_W)) if self.priors is not None else (lambda q: {})
        order = (lambda q: self.priors.mix(q, UNIT_ORDER_W)) if self.priors is not None else None
        ctx = C.Ctx(self.sim, self.account, self.situation(s), targets, pri,
                    seeds=SEEDS[:1] if quick else C.FULL_SEEDS, order_prior=order)
        ctx.batch_people = ctx.batch_relics = quick and self._score_search(s)
        return ctx

    def _decide(self, values: list[float], valid: list[int], labels: list[str], what: str, sims: int, t0: float,
                extra: dict[int, str] | None = None) -> Choice:
        if not values:
            return Choice(valid[0] if valid else 0, by="默认", reason=f"{what}一个都没算出来，选第 1 个", sims=sims, seconds=round(time.time() - t0, 2))
        order = sorted(range(len(values)), key=lambda i: (-values[i], valid[i]))
        top = order[0]
        same = len(order) > 1 and abs(values[order[1]] - values[top]) < C.TIE
        best_v = values[top]
        how = f"带上它以后（首领 + 0.5 × 极难）平均多 {best_v:+.3f} 分" if abs(best_v) >= 1e-4 else "几个选项量出来都差不多"
        reason = f"选了以后打接下来的首领和这一层的极难：{how}" + ("（前两项相差不到 0.01，取先验更好的）" if same else "")
        if sims == 0:                            # 一场都没模拟（接手的一局还没进编队、名单不知道）：别说成「量出来差不多」
            reason = "名单还不知道（接手的一局，进编队以前），一场都没模拟，按先验选"
        ranking = [{"第几项": valid[i] + 1, "是什么": labels[valid[i]], "价值": round(values[i], 4),
                    **({"选谁": extra[valid[i]]} if extra and valid[i] in extra else {})} for i in order]
        return Choice(valid[top], sims=sims, reason=reason, seconds=round(time.time() - t0, 2), ranking=ranking)

    def pick_relic(self, s: Any, candidates: list[Any], stars: list[int] | None = None, high_star: bool = False) -> Choice:
        """遗物三选一。high_star（「更多选项」里的「选遗物奖励只选高星」，用户 2026-12-03 06:19 要的）：
        只在星数最高的那几件里挑，挑哪件照常模拟着量；stars = 画面上每张卡数出来几颗星（0 = 没数出来），没认出编号的那几件靠它知道几星。"""
        self._ready()
        t0 = time.time()
        keep, note = self._high_star(candidates, stars) if high_star else (None, "")
        lead = note + "；" if note else ""
        valid = [(i, r) for i, r in enumerate(candidates) if isinstance(r, int) and r in self.gd.relics and (keep is None or i in keep)]
        labels = [self.relics[r]["名字"] if isinstance(r, int) and r in self.relics else "没读出名字的那件" for r in candidates]
        if keep is not None and len(keep) == 1:
            return Choice(keep[0], reason=note, seconds=round(time.time() - t0, 2))
        if keep is not None and not valid:
            return Choice(keep[0], by="默认", reason=lead + "这几件都没读出名字，没法模拟，选其中第 1 件（之后会到遗物页核对）",
                          seconds=round(time.time() - t0, 2))
        if not valid:
            return Choice(0, by="默认", reason=lead + "几件遗物都没读出名字，没法模拟，选第 1 件（之后会到遗物页核对）", seconds=0.0)
        if len(valid) == 1:
            return Choice(valid[0][0], reason=lead + "只有这一件读出了名字（读不出名字的遗物没法模拟）", seconds=0.0)
        if any(not isinstance(r, int) for r in s.relics):
            return Choice(valid[0][0], by="默认", reason=lead + "手里的遗物有没读出编号的，没法模拟，选第一件读出名字的", seconds=0.0)
        budget = self._budget("选遗物", t0)
        with self._live():
            ctx = self._ctx(s)
            C.find_bases(ctx, budget.part(BASE_SHARE["选遗物"]), _stable("base", tuple(self.usable_roster(s))))
            table = self.priors.extra.get("relic_table") if self.priors is not None else None
            vals = C.relic_values(ctx, [r for _i, r in valid], budget, {int(k): v for k, v in (table or {}).items()})
        ch = self._decide(vals, [i for i, _r in valid], labels, "遗物", ctx.sims, t0)
        return dataclasses.replace(ch, reason=lead + ch.reason) if lead else ch

    def _high_star(self, candidates: list[Any], stars: list[int] | None) -> tuple[list[int] | None, str]:
        """「选遗物奖励只选高星」：每件几星——认出编号的按游戏资料（relic_star），没认出编号的按画面上数出来的星。
        返回（星数最高的那几项, 说明）；有一件看不出几星就不用这条规则，返回（None, 说明），照平常选。"""
        got: list[int | None] = []
        for i, r in enumerate(candidates):
            seen = int(stars[i]) if stars is not None and i < len(stars) and stars[i] else 0
            if isinstance(r, int) and r in self.relics:
                got.append(int(self.relics[r]["星"]))
            elif seen > 0:
                got.append(seen)
            elif stars is None and isinstance(r, dict) and r.get("标记"):
                got.append(int(r["标记"]))                 # 没给画面上的星数：名字没读出来时记的「标记」就是数出来的星数
            else:
                got.append(None)
        miss = [str(i + 1) for i, g in enumerate(got) if g is None]
        if not got or miss:
            return None, f"勾了「选遗物奖励只选高星」，但第 {'、'.join(miss) or '1'} 件看不出几星，这次照平常选"
        top = max(g for g in got if g is not None)
        keep = [i for i, g in enumerate(got) if g == top]
        stars_txt = "、".join(f"★{g}" for g in got)
        if len(keep) == 1:
            return keep, f"只选高星（三件是 {stars_txt}），★{top} 的只有第 {keep[0] + 1} 件，选它"
        return keep, f"只选高星（三件是 {stars_txt}），只在 ★{top} 的第 {'、'.join(str(i + 1) for i in keep)} 件里挑"

    def pick_unit(self, s: Any, candidates: list[Any]) -> Choice:
        self._ready()
        t0 = time.time()
        valid = [(i, u) for i, u in enumerate(candidates) if self.available(u) and u not in s.roster]
        missing = [self.coverage.reason(u) for u in candidates if type(u) is int and not self.available(u)]
        note = ("、".join(dict.fromkeys(missing)) + "，暂不模拟或派出。") if missing else ""
        labels = [self.units.get(u, "没认出来的那个") if type(u) is int else "没认出来的那个" for u in candidates]
        if not valid:
            # 这是游戏强制领取的奖励。无可比较项时仍可领卡，编队会另查练度。
            first = next((i for i, u in enumerate(candidates) if self.available(u)), 0)
            return Choice(first, by="默认", reason=note + f"没有可比较的新角色，领取第 {first + 1} 张。", seconds=0.0)
        if len(valid) == 1:
            return Choice(valid[0][0], reason=note + "只有这张卡可用于选队。", seconds=0.0)
        if any(not isinstance(r, int) for r in s.relics):
            return Choice(valid[0][0], by="默认", reason=note + "遗物编号不全，选第一张可用卡。", seconds=0.0)
        budget = self._budget("选人", t0)
        with self._live():
            ctx = self._ctx(s)
            C.find_bases(ctx, budget.part(BASE_SHARE["选人"]), _stable("base", tuple(self.usable_roster(s))))
            vals = C.unit_values(ctx, [u for _i, u in valid], budget)
        choice = self._decide(vals, [i for i, _u in valid], labels, "招人", ctx.sims, t0)
        choice.reason = note + choice.reason
        return choice

    def _mark_like(self, s: Any, opts: list[P.MarkOption | None], labels: list[str], what: str, limit: str) -> Choice:
        t0 = time.time()
        valid = [(i, o) for i, o in enumerate(opts) if o is not None]
        if not valid:
            return Choice(0, by="默认", reason=f"{what}的选项一个都没认出来，选第 1 个", seconds=0.0)
        if len(valid) == 1 or any(not isinstance(r, int) for r in s.relics):
            return Choice(valid[0][0], by="默认", reason=f"只认出一个{what}选项，或者手里的遗物有没读出编号的，没法模拟", seconds=0.0)
        owned = list(getattr(self.account, "units", {}) or {})
        specs = [C.MarkSpec(o.pick, o.count, self._pool(owned, o, s.roster), o.describe()) for _i, o in valid]
        budget = self._budget(limit, t0)
        with self._live():
            ctx = self._ctx(s)
            C.find_bases(ctx, budget.part(BASE_SHARE.get(limit, 0.6)), _stable("base", tuple(self.usable_roster(s))))
            vals = C.mark_values(ctx, specs, budget)
        ch = self._decide(vals, [i for i, _o in valid], labels, what, ctx.sims, t0)
        approx = sorted({o.approx for _i, o in valid if o.approx})
        if approx:
            ch.reason += "（" + "；".join(approx) + "）"
        return ch

    def pick_mark(self, s: Any, marks: list[Any]) -> Choice:
        self._ready()
        opts = [P.parse_mark(m) for m in marks]
        labels = [str(m or "没认出来") for m in marks]
        pre = self._pre_mark_answer(s, opts, labels)
        if pre is not None:
            return pre
        return self._mark_like(s, opts, labels, "印记", "印记")

    # ---------------------------------------------------------------- 道中提前算连结印记
    def _mark_spec(self, s: Any) -> tuple:
        """提前算印记的那道题是哪道：此刻的局面（名单、遗物、金币）+ 所在区域 + 要看的首领（和当场答题用的现场一样）。"""
        area = max(1, min(5, int(s.area or 1)))
        return ("pre_mark", self.situation(s), (area,) + tuple(self._boss_target(s)), False, ())

    def pre_marks(self, s: Any) -> str:
        """下一格是连结印记格子（2026-12-05 你要的）：趁道中，后台按现在的名单、遗物、金币、所在区域，
        把五个属性的随机印记 ×3 一起量一遍（量法和当场答题一样，时间给到 PRE_MARK_SECONDS），排在后台第一位
        （正在算的首领那一段先停下让它）。到了印记页面直接从给的三个里挑量出来最好的（见 _pre_mark_answer）。
        同一个局面只算一次；局面变了就换成新的（只留最新的一个）。返回要说给你听的一句（开始算的时候），别的时候返回空串。"""
        if not self.background_on or self.gd is None or not self.sim.ready or not s.roster:
            return ""
        if any(not isinstance(r, int) for r in s.relics):
            return ""
        spec = self._mark_spec(s)
        if not spec[1].roster:
            return ""
        with self._queue_lock:
            st = self._marks.get(spec)
            if st is not None and not st.cancel:
                return ""                                     # 这个局面已经在算 / 算完了
            for k, v in self._marks.items():
                v.cancel = True
                if k in self._queue:
                    self._queue.remove(k)
            self._marks.clear()
        owned = list(getattr(self.account, "units", {}) or {})
        specs = [C.MarkSpec(o.pick, o.count, self._pool(owned, o, s.roster), o.describe()) for o in MARK_TILE]
        run = C.MarkRun(self._ctx(s), specs, rng_seed=_stable("base", tuple(self.usable_roster(s))))
        st = _MarkPre(spec, run, tuple(f"{P.ELEMENTS[o.value - 1]}属性的随机印记×3" for o in MARK_TILE))
        with self._queue_lock:
            self._marks[spec] = st
            self._queue.insert(0, spec)
        self._nudge.set()
        sit = spec[1]
        if self.log is not None:
            self.log.event("pre_mark", area=spec[2][0], roster=len(sit.roster), relics=len(sit.relics), coins=sit.coins,
                           pools=[len(x.pool) for x in specs])
        return (f"下一格是连结印记格子：趁道中，后台先把五个属性的随机印记×3 都模拟一遍（现在 {len(sit.roster)} 个角色），"
                "到了直接选。")

    def _mark_step(self, spec: tuple) -> bool:
        """后台算提前算印记那道题。返回 True = 算完了 / 作废了；False = 被当场要答的题打断，下一轮接着算。"""
        st = self._marks.get(spec)
        if st is None or st.cancel or st.done:
            return True
        st.rounds += 1
        st.run.step(lambda: self._urgent.is_set() or self._closed.is_set() or st.cancel, PRE_MARK_BASE, PRE_MARK_SECONDS)
        if st.cancel:
            return True
        if st.run.done or st.run.seconds >= PRE_MARK_SECONDS:
            st.done = True
            self._mark_event(st, "pre_mark_done", st.run.values())
            return True
        return False

    def _mark_event(self, st: "_MarkPre", kind: str, values: list[float]) -> None:
        if self.log is None:
            return
        run = st.run
        self.log.event(kind, seconds=round(run.seconds, 2), base_seconds=round(run.base_seconds, 2), sims=run.ctx.sims,
                       measured=len(run.gains), people=len(run.people), rounds=st.rounds,
                       values={lab: round(v, 4) for lab, v in zip(st.labels, values)})

    def _pre_mark_answer(self, s: Any, opts: list[Any], labels: list[str]) -> Choice | None:
        """道中提前算好的连结印记（见 pre_marks）：局面对得上、给的选项都是五个属性的随机印记 ×3，就直接拿它挑。
        后台还没算完：基准队找好了的，只接着量给的这几个池（不从头算），最多再算「印记」的判断时间；基准队还没找好的照常当场算
        （当场算时已经模拟过的战斗有缓存，不重算）。对不上（局面变了、给的不是这几种）返回 None，照常当场算。"""
        if not self._marks:
            return None
        valid = [(i, o) for i, o in enumerate(opts) if o is not None]
        if len(valid) < 2 or any(not isinstance(r, int) for r in s.relics) or any(o not in MARK_TILE for _i, o in valid):
            return None
        spec = self._mark_spec(s)
        st = self._marks.get(spec)
        if st is None or st.cancel:
            return None
        t0 = time.time()
        offered = [st.run.specs[MARK_TILE.index(o)] for _i, o in valid]
        how = "后台已经算完了"
        if not st.done:
            if not st.run.bases_done:
                return None
            with self._live():
                before = st.run.seconds
                st.run.focus(offered)
                st.run.step(lambda: False, PRE_MARK_BASE, PRE_MARK_SECONDS + self._limit("印记"),
                            deadline=t0 + self._limit("印记") * TIME_SAFETY)
            st.done = True
            how = f"后台算了 {before:.1f} 秒，到了这里又只量给的这几个、接着算了 {st.run.seconds - before:.1f} 秒"
        vals = st.run.values(offered)
        ch = self._decide(vals, [i for i, _o in valid], labels, "印记", st.run.ctx.sims, t0)
        ch.reason = (f"道中提前算好的（五个属性的随机印记×3 一起量，{how}，一共量了 {len(st.run.gains)} 个人、"
                     f"模拟 {st.run.ctx.sims} 场）：" + ch.reason)
        self._mark_event(st, "pre_mark_used", st.run.values())
        with self._queue_lock:
            if spec in self._queue:
                self._queue.remove(spec)
            self._marks.pop(spec, None)
        return ch

    def pick_event(self, s: Any, roles: list[Any]) -> Choice:
        """公会管理协会：两种职能选一种，来 2 个这一职能的随机角色（= 两个「职能随机 ×2」印记二选一）。"""
        self._ready()
        opts = [P.MarkOption("random", 2, "role", r) if r in P.ROLES else None for r in roles]
        return self._mark_like(s, opts, [str(r or "没认出来") for r in roles], "公会管理协会", "事件")

    # ---------------------------------------------------------------- 空闲时提前算
    def precompute(self, s: Any, single: bool = False) -> None:
        """名单、遗物、所在的层变了：后台提前算「接下来那只首领」（见 pre_boss 的完整方法、这里只补一道快速的）。

        2026-12-07 起不再为整层排通用队：那是 36 关（普通）/ 12~14 关（极难）× 48 队一批的大活，一局三万多场、
        大半中途作废，而真打的时候当场算只要 1~3 秒、那几秒画面是静止的。"""
        if not self.background_on or self.gd is None or not self.sim.ready or not s.roster:
            return
        if any(not isinstance(r, int) for r in s.relics):
            return
        sit = self.situation(s)
        if not sit.roster:
            return
        area = max(1, min(5, int(s.area or 1)))
        single = single and area <= 3            # 「第三层首领一队过不了就重开」只管区域 3 首领；区域 4、5 接下来的是最终首领，照旧几队接力
        # 2026-12-07：这里原来还会为「这一层的全部普通关（36 关）/ 全部极难关（12~14 关）」各排一道通用队。
        # 实测一局下来后台这样算掉三万多场（缓存行 62k/局，运行记录里只看得到 23k，差的就是它），
        # 而其中大部分在中途被取消（名单/遗物一变就 replace），算出来的结果也未必对得上真打的那一关（36 关里挑 1）。
        # 真要打的时候当场算 1~3 秒，而那 1~3 秒画面是静止的、不缺帧。所以只留「接下来那只首领」这种一关就够用的。
        jobs: list[tuple] = []
        bq = self._boss_target(s)
        if bq and not (len(bq) == 1 and self._pre_live(int(bq[0]))):     # 这只首领正在提前算（完整方法）：不再另排快速的
            one = self.boss_one_team and len(bq) == 1 and not single      # 只编一队的首领：按普通战那样找最快的一队
            jobs.append(("boss" if len(bq) == 1 and not single and self.boss_teams > 1 and not one else "one",
                         sit, tuple(bq), len(bq) > 1, ()))
        self._submit(jobs, front=False, replace=True)

    # ---------------------------------------------------------------- 进入区域 3 / 区域 5：提前算首领
    def pre_boss(self, s: Any, single: bool = False) -> str:
        """进入区域 3（区域 3 首领）/ 区域 5（最终首领）以后：趁道中空闲，后台用现在手上的角色把接下来的首领用完整方法算一遍，
        排在后台第一位（有当场要答的题照样先让开；一次连着算 PRE_SLICE 秒就让后面的题也算一会儿）。打首领时直接用算好的。
        名单、遗物、金币变了：换成新局面接着算，上一个局面最好的几队带过去当起点（不从头找）。
        single = 只许一队（区域 3 首领勾了「第三层首领一队过不了就重开」）。首领是谁开局没看到就不算。
        返回要说给你听的一句（这一层第一次开始算、或者算不了的时候），别的时候返回空串。"""
        if not self.background_on or self.gd is None or not self.sim.ready or not s.roster:
            return ""
        if any(not isinstance(r, int) for r in s.relics):
            return ""
        which = "区域 3 首领" if int(s.area or 1) <= 3 else "最终首领"
        bq = self._boss_target(s)
        if len(bq) != 1:
            if which in self._pre_said:
                return ""
            self._pre_said.add(which)
            return f"{which}是谁开局没看到，不提前算（打它的时候照常快速判断）。"
        quest = int(bq[0])
        sit = self.situation(s)
        if not sit.roster:
            return ""
        relay = not single and self.boss_teams > 1 and not self.boss_one_team
        spec = ("pre_boss" if relay else "pre_one", sit, (quest,), False, ())
        with self._queue_lock:
            st = self._full.get(spec)
            if st is not None and not st.cancel:
                return ""                                     # 这个局面已经在算 / 算完了
            olds = [(k, v) for k, v in self._full.items() if k[0] in PRE_KINDS and k[2] == (quest,) and not v.cancel]
            # 2026-12-11：局面只差金币（逛完商店金币从 8,715 掉到 405）就整道重开，实测一局重开 5 次、
            # 后台永远在「重新收敛」，打首领时只剩 7.8 秒的快速判断。只要是同一套阵容同一批遗物，就接着算，不重开。
            if any(self._same_squad(v.spec[1], sit) for _k, v in olds):
                return ""
            prev = max((v for _k, v in olds), key=lambda v: v.started, default=None)
            for k, v in olds:
                v.cancel = True                               # 上一个局面的停下（记账留在它身上：带好队过来用）
                if k in self._queue:
                    self._queue.remove(k)
                self._full.pop(k, None)
            new = _Full(spec, which=which, first=prev.first if prev is not None else time.time(),
                        changes=prev.changes + 1 if prev is not None else 0, prev=prev)
            self._full[spec] = new
            self._queue.insert(0, spec)
        if self.log is not None:
            self.log.event("pre_boss", which=which, quest=quest, relay=relay, roster=len(sit.roster), relics=len(sit.relics),
                           coins=sit.coins, changes=new.changes)
        if prev is not None or ("start", which) in self._pre_said:      # 这一层已经说过了：换局面只记一笔，不再说
            return ""
        self._pre_said.add(("start", which))
        return (f"进入这一层了：趁道中空闲，后台开始用现在手上的 {len(sit.roster)} 个角色提前算{which}"
                f"（{'几队接力' if relay else '只许一队'}，完整方法）；来了人、拿了遗物就换成新的局面接着算，打它的时候直接用算好的。")

    def _pre_live(self, quest: int) -> bool:
        with self._queue_lock:
            return any(k[0] in PRE_KINDS and k[2] == (quest,) and not v.cancel for k, v in self._full.items())

    def _pre_take(self, quest: int) -> _Full | None:
        """要打这只首领了：拿走最近一个局面的那道提前算的，后台不再为它算（调用时手里拿着 _work，后台这时不在算）。"""
        with self._queue_lock:
            mine = [(k, v) for k, v in self._full.items() if k[0] in PRE_KINDS and k[2] == (quest,)]
            self._queue = [j for j in self._queue if not (j[0] in PRE_KINDS and j[2] == (quest,))]
            for _k, v in mine:
                v.cancel = True
            for k, _v in mine:
                self._full.pop(k, None)
        if not mine:
            return None
        return max((v for _k, v in mine), key=lambda v: v.started)

    def _pre_ev(self, st: _Full) -> Evaluator:
        what, sit, quests, _generic, _lost = st.spec
        return st.ev if st.ev is not None else self._ev(sit, list(quests))

    def _pre_best(self, st: _Full | None) -> list[Team]:
        """提前算的那道里最好的几队（几队接力：方案里的几队 + 一队打得最好的几支），拿去当起点。要在手里拿着 _work 时调用。"""
        if st is None:
            return []
        what, sit, quests, _generic, _lost = st.spec
        ev = self._pre_ev(st)
        out: list[Team] = list(st.starts)
        try:
            if what == "pre_boss":
                book = B.BossBook(ev, int(quests[0]))
                plan = st.result if st.done and st.result is not None else B._choose(book, book.teams(), self.boss_teams)
                if plan is not None:
                    out = [norm(t) for t in plan.teams] + out
                ranked = sorted(book.teams(), key=lambda t: (book.seconds(t) is None, book.seconds(t) or 0.0, -book.damage(t), t))
                out += ranked[:PRE_CARRY]
            else:
                size = min(5, len(sit.roster))
                fin = st.result if st.done and st.result else _Shooter(ev, list(quests), Budget()).finals(
                    self.verify_top, budget_check=False, within=sit.roster, size=size)
                out = [norm(x.team) for x in (fin or [])] + out
                out += [norm(t) for t, _v in _Shooter(ev, list(quests), Budget()).ranked()[:PRE_CARRY]]
        except Exception:  # noqa: BLE001 —— 拿不到就当没有，照常从先验开始
            pass
        return list(dict.fromkeys(norm(t) for t in out if t))[:PRE_CARRY + self.boss_teams]

    def _pre_lead(self, st: _Full, sit: Situation) -> str:
        same = self._same_squad(st.spec[1], sit)
        took = f"这个局面算了 {st.seconds:.0f} 秒、比了 {st.sims} 场" if same else "现在这个局面还没来得及算"
        return (f"{st.which or '首领'}进入这一层时就开始提前算了（{time.time() - st.first:.0f} 秒前开始，换过 {st.changes} 次局面，{took}），"
                f"拿它找到的好队当起点快速判断：")

    def _pre_answer(self, sit: Situation, quests: list[int], boss: bool, st: _Full, t0: float) -> TeamAnswer | None:
        """提前算的局面就是现在这个：几队接力算完了、或者在这个局面上已经算了 PRE_TRUST 秒，直接用它的方案（不再花首领判断时间）。
        只许一队的照常快速判断——记账是热的（同一个局面），很快就收敛。返回 None = 照常判断。"""
        if not boss or st.spec[0] != "pre_boss" or not self._same_squad(st.spec[1], sit) or not (st.done or st.seconds >= PRE_TRUST):
            return None
        quest = int(quests[0])
        ev = self._pre_ev(st)
        plan = st.result if st.done else None
        if plan is None:
            book = B.BossBook(ev, quest)
            plan = B._final(book, B._choose(book, book.teams(), self.boss_teams), Budget(), self.boss_teams, set())
        if plan is None or not plan.teams:
            return None
        head = (f"{st.which or '首领'}进入这一层时就开始提前算了（{time.time() - st.first:.0f} 秒前开始，换过 {st.changes} 次局面；"
                f"现在这个局面算了 {st.seconds:.0f} 秒、比了 {st.sims} 场{'，算完了' if st.done else ''}），直接用它的方案：")
        return self._boss_answer(ev, quest, plan, [], t0, lead=head,
                                 method="提前算好的（算完了）" if st.done else "提前算的（还没算完，用目前最好的）")

    def hold(self) -> None:
        """战斗、看剧情这种「这一段时间不会问我任何题」的空档：后台先别算了。

        2026-12-07 实测：后台预计算峰值占到 9.5 个核，而蓝叠只有 4 个 vCPU，战斗时 FPS 从 29 掉到 23，
        一场仗被拖长两成（现实/游戏内比值 1.07~2.29）。空档里让模拟程序歇着，帧率回来、仗打完得更快，
        腾出来的时间照样还给后台。算过的场次都在 sim_cache.sqlite 里，暂停不亏。
        """
        self._hold += 1
        self._urgent.set()

    def release(self) -> None:
        """hold() 的反操作（计数归零才真的放开后台）。"""
        self._hold = max(0, self._hold - 1)
        if not self._hold:
            self._urgent.clear()

    def stop_precompute(self) -> None:
        """这一局结束了：没算完的作废，这一局的记账也不留了。"""
        self._pre_said = set()
        with self._queue_lock:
            self._queue.clear()
        for st in self._full.values():
            st.cancel = True
        for mk in self._marks.values():
            mk.cancel = True
        with self._work:
            self.evs.clear()
            self._full.clear()
            self._marks.clear()

    def _submit(self, jobs: list[tuple], front: bool, replace: bool = False) -> None:
        with self._queue_lock:
            if replace:
                for j in self._queue:
                    if j not in jobs and j[0].startswith("full") and j in self._full:
                        self._full[j].cancel = True          # 换了下一场（打赢了、走到下一格）：战斗时的正常判断不用再算
                self._queue = [j for j in self._queue if j in jobs or (j[0] in PRE_KINDS and j in self._full and not self._full[j].cancel)
                               or (j[0] == "pre_mark" and j in self._marks and not self._marks[j].cancel)]
            for j in jobs:
                if j in self._queue:
                    self._queue.remove(j)
                if front:
                    self._queue.insert(0, j)
                else:
                    self._queue.append(j)

    def _step(self, spec: tuple) -> bool:
        """后台算一小步。返回 True = 这道题不用再算了（这一步一场新的都没算出来）。"""
        what, sit, quests, generic, lost = spec
        if what == "pre_mark":
            self._sim_cap(self.bg_sims or None)
            try:
                return self._mark_step(spec)
            finally:
                self._sim_cap(None)
        if what.startswith("full") or what in PRE_KINDS:
            return self._full_step(spec)
        self._sim_cap(self.bg_sims or None)               # 后台一道题也有场数上限（BG_SIMS）
        try:
            return _bg_one(self, what, sit, quests, generic, lost)
        finally:
            self._sim_cap(None)

    def _full_step(self, spec: tuple) -> bool:
        """派一步后台判断，顺带把「这道题还剩多少场」挂到模拟闸门上。

        2026-12-07 评审（astra）抓到的 bug：BG_SIMS 的上限只在 stop() 里看 st.sims，而 st.sims 要等 _full_step_raw
        跑到末尾（judge.py 里 st.sims += ev.sims - before）才更新，所以一步之内上限根本看不见——进这一步时
        才 3990 场，这一步还能再发几百场。现在进这一步前就把剩余额度下发，finally 清掉，步内也不会超。"""
        st = self._full.get(spec)
        if st is not None and self.bg_max_seconds and st.seconds >= self.bg_max_seconds and not st.done:
            st.done = True                           # 算够久了：按目前最好的收尾（算过的都在缓存里，取消不亏）
            if self.log is not None:
                self.log.event("bg_seconds_capped", what=spec[0], seconds=round(st.seconds, 1), sims=st.sims)
            return True
        left: int | None = None
        if self.bg_sims:
            left = int(self.bg_sims - (st.sims if st is not None else 0))
            if left <= 0 and st is not None:
                st.done = True                       # 额度用完了：按目前最好的收尾，不再发新的
                if self.log is not None:
                    self.log.event("bg_budget_exhausted", sims=st.sims, cap=self.bg_sims)
                return True
        self._sim_cap(left)
        try:
            return self._full_step_raw(spec)
        finally:
            self._sim_cap(None)

    def _full_step_raw(self, spec: tuple) -> bool:
        """战斗时在后台跑的正常判断：一直算到算完；有当场要答的题、或者这道题作废了，就在两批模拟之间停下（返回 False，
        下一轮接着算——算过的都在记账里，不重算）。返回 True = 算完了或者作废了，从队列里拿掉。"""
        st = self._full.get(spec)
        if st is None:
            if spec[0] in PRE_KINDS:                 # 提前算首领的那道已经换掉 / 拿走了：不再算
                return True
            st = self._full[spec] = _Full(spec)
        if st.done or st.cancel:
            return True
        what, sit, quests, generic, lost = spec
        halted = threading.Event()
        pre = what in PRE_KINDS
        if pre and st.prev is not None:          # 换了局面：先从上一个局面那道里拿好队当起点（它的记账还留着），拿完就放掉
            st.starts, st.prev = tuple(self._pre_best(st.prev)), None

        def stop() -> bool:
            if (self._urgent.is_set() or self._closed.is_set() or st.cancel or st.seconds + (time.time() - t0) > FULL_MAX_SECONDS
                    or (pre and time.time() - t0 > PRE_SLICE) or self._nudge.is_set()
                    or bool(self.bg_sims and st.sims >= self.bg_sims)):
                halted.set()
                return True
            return False

        t0 = time.time()
        budget = Budget(stop=stop)
        st.rounds += 1
        if what in ("full_boss", "pre_boss"):
            quest = int(quests[0])
            ev = st.ev = self._ev(sit, [quest])
            before = ev.sims
            ev.halt = stop
            try:
                plan = B.full_boss(ev, quest, sit.roster, self._prior([quest]), k=self.boss_teams,
                                   rng_seed=_stable("full", quest, sit.roster, sit.relics), budget=budget, exclude=lost,
                                   starts=list(st.starts) + self._openings(sit, [quest], 5))
            finally:
                ev.halt = None
            result: Any = plan
        else:
            qs = self._hardest(list(quests), SCREEN_QUESTS) if generic and len(quests) > SCREEN_QUESTS else list(quests)
            ev = st.ev = self._ev(sit, qs)
            size = min(5, len(sit.roster))
            before = ev.sims
            ev.halt = stop
            try:
                full_one(ev, qs, sit.roster, size, rng_seed=_stable("full", tuple(qs), sit.roster, sit.relics), budget=budget,
                         prior=self._prior(qs), exclude=lost, starts=list(st.starts) + self._openings(sit, qs, size), **FULL_ONE)
                result = None if halted.is_set() else _Shooter(ev, qs, Budget(stop=stop)).finals(
                    self.verify_top, budget_check=False, within=sit.roster, size=size, exclude=lost)
            finally:
                ev.halt = None
        st.seconds += time.time() - t0
        st.sims += ev.sims - before
        over = st.seconds >= FULL_MAX_SECONDS or bool(self.bg_sims and st.sims >= self.bg_sims)
        if st.cancel:
            self._full_event(st, "cancelled")
            return True
        if halted.is_set() and not over:
            return False
        st.done, st.result = True, result
        self._full_event(st, "timeout" if over else "done")
        return True

    def _full_event(self, st: _Full, how: str) -> None:
        if self.log is None:
            return
        best: Any = None
        if st.result is not None:
            r = st.result
            best = [list(t) for t in r.teams] if hasattr(r, "teams") else (list(r[0].team) if r else None)
        self.log.event("full_" + how, what=st.spec[0], quests=list(st.spec[2]), lost=len(st.spec[4]), sims=st.sims,
                       seconds=round(st.seconds, 1), rounds=st.rounds, best=best)

    def _background(self) -> None:
        """后台：一小步一小步地算队列里的题；有当场要答的题就让开（最多让它等一小步）。"""
        steps: dict[tuple, int] = {}
        while not self._closed.is_set():
            if self._urgent.is_set() or not self._queue or not self.sim.ready:
                time.sleep(0.2)
                continue
            with self._queue_lock:
                if not self._queue:
                    continue
                mark = next((j for j in self._queue if j[0] == "pre_mark"), None)
                if mark is not None and self._queue[0] != mark:      # 提前算印记总是先算（要赶在走到印记格之前）
                    self._queue.remove(mark)
                    self._queue.insert(0, mark)
                spec = self._queue[0]
                if spec[0] == "pre_mark" or mark is None:
                    self._nudge.clear()                              # 让开就是为了它：轮到它了（或者它已经不在了），别的不用再让
            with self._work:
                if self._urgent.is_set():
                    continue
                self._gate_mode(False)                             # 后台：压到 bg_share + 低于正常
                t0 = time.time()
                try:
                    finished = self._step(spec)
                except Exception as e:  # noqa: BLE001 —— 后台出错不影响当场答题：记一笔，丢掉这道题
                    if self.log is not None:
                        self.log.event("judge_background_error", error=f"{type(e).__name__}: {e}")
                    finished = True
            spent = time.time() - t0
            if spent > 0.02 and self.bg_ratio < 0.999:             # 算多久歇多久（默认已经改成 1.0：不歇了）
                # 评审（neon）第 2 条：Job 速率上限本身已经是内核级均匀限流，再叠「算 1 秒睡 1 秒」等于把后台吞吐腰斩，
                # 后台算不完缓存 → 到时前台只能满速硬算，反而更卡。这里只保留一个很短的让出，并且能被停机打断。
                self._closed.wait(min(3.0, spent * (1.0 / self.bg_ratio - 1.0)))
            steps[spec] = steps.get(spec, 0) + 1
            if finished or (steps[spec] >= BACKGROUND_STEPS and not spec[0].startswith("full") and spec[0] not in PRE_KINDS
                            and spec[0] != "pre_mark"):
                with self._queue_lock:
                    if spec in self._queue:
                        self._queue.remove(spec)
                steps.pop(spec, None)
            elif spec[0] in PRE_KINDS:                   # 提前算首领算满一段：排到别的题后面，轮着来
                with self._queue_lock:
                    if len(self._queue) > 1 and self._queue[0] == spec:
                        self._queue.append(self._queue.pop(0))


def _bg_one(j: "Judge", what: str, sit: Situation, quests: Any, generic: bool, lost: list[Team]) -> bool:
    """后台算一小步的正文（原来在 Judge._step 里；2026-12-07 抽出来是为了套上模拟场数的闸门）。"""
    qs_all = list(quests)
    budget = Budget(deadline=time.time() + BACKGROUND_STEP)
    if what == "boss":
        ev = j._ev(sit, qs_all)
        before = ev.sims
        B.quick_boss(ev, qs_all[0], sit.roster, budget, j._prior(qs_all), k=j.boss_teams,
                     openings=j._openings(sit, qs_all, 5), rng_seed=_stable(qs_all[0], sit.roster, sit.relics), exclude=lost)
        return ev.sims == before
    qs = j._hardest(qs_all, SCREEN_QUESTS) if generic and len(qs_all) > SCREEN_QUESTS else qs_all
    ev = j._ev(sit, qs)
    before = ev.sims
    size = min(5, len(sit.roster))
    quick_one(ev, qs, sit.roster, size, budget, j._prior(qs), openings=j._openings(sit, qs, size),
              rng_seed=_stable(tuple(qs), sit.roster, sit.relics), exclude=lost, finals=0)
    return ev.sims == before


@dataclasses.dataclass
class _Full:
    """战斗时在后台跑的一道正常判断（完整方法）：spec = (full_one / full_boss, 局面, 关卡, 是不是通用队, 输过的队)。"""
    spec: tuple
    started: float = dataclasses.field(default_factory=time.time)
    seconds: float = 0.0                         # 实际算了多久（让开的时间不算）
    sims: int = 0                                # 这道题新算了多少场
    rounds: int = 0                              # 跑了几轮（被当场要答的题打断一次算一轮）
    done: bool = False
    cancel: bool = False                         # 这一场打赢了 / 换了下一场：不用再算
    result: Any = None                           # 算完以后：一队 → 前 3 名的成绩（补齐了 5 个种子）；首领 → 方案（boss.Plan）
    which: str = ""                              # 提前算首领：「区域 3 首领」/「最终首领」
    first: float = 0.0                           # 提前算首领：这一层第一次开始算的时刻（换局面也不变）
    changes: int = 0                             # 提前算首领：换过几次局面
    prev: Any = None                             # 提前算首领：上一个局面的那道（后台第一步从它那里拿好队当起点，拿完就放掉）
    starts: tuple = ()                           # 提前算首领：带过来的起点队
    ev: Any = None                               # 这道题用的记账（后台算的时候记下；局面多了记账表清掉时也还拿得到）


@dataclasses.dataclass
class _MarkPre:
    """道中提前算的一道连结印记题：spec = ("pre_mark", 局面, (区域, 首领…), False, ())，run = choice.MarkRun（五个属性一起量）。"""
    spec: tuple
    run: Any
    labels: tuple                                # 五个印记给人看的写法（和 MARK_TILE 一一对应）
    started: float = dataclasses.field(default_factory=time.time)
    rounds: int = 0                              # 后台跑了几轮（被当场要答的题打断一次算一轮）
    done: bool = False
    cancel: bool = False                         # 局面变了 / 这一局结束了：不用再算


def _prior_of(prior: Any, unit: int) -> float:
    """先验里某个人的分；没有就当作最低（MISSING）。"""
    try:
        v = prior.get(unit, -1.0)
        return -1.0 if v is None else float(v)
    except Exception:  # noqa: BLE001
        return -1.0


class _NoGuild:
    """认不出的公会：没有开局遗物、没有成员表。"""
    start_relic = 0
    add_relic = 0
    members: tuple = ()
    name = ""
    id = 0


def _replace_win(sc: Any, win: float) -> Any:
    import dataclasses
    return dataclasses.replace(sc, win=win)


def _stable(*parts: Any) -> int:
    """每次运行都一样的随机种子（Python 自己的 hash 每次启动都不一样，同一道题会搜出不同的路）。"""
    return zlib.crc32(repr(parts).encode("utf-8"))


LIVE_SAY_FIRST, LIVE_SAY_EVERY = 20.0, 60.0      # 当场答题等后台让开：等了这么久说第一句，之后每隔这么久说一句


class _Live:
    """当场答题：叫后台先让开，拿到模拟程序再算。"""

    def __init__(self, judge: Judge):
        self.judge = judge

    def __enter__(self) -> "_Live":
        """后台正在算的那一批算完才让得开。以前这里一声不响地等（2026-12-06 排查包 182357：后台那一批在等模拟程序现下资源，
        工具停在三选一上 25 分钟，运行记录里一行也没有）：等久了往运行记录里说一句在等什么。等多久由模拟那边定
        （在下载就等、下不成会报错让开，见 Simulator._slow_watch）。"""
        j = self.judge
        j._ensure_gate()                  # 模拟程序换过进程就重绑闸门
        j._urgent.set()
        j._gate_mode(True)                # 先放开、再等锁（评审 neon 的优先级继承）：正在飞的那批后台批次立刻满速跑完，
                                          # 才可能马上把 _work 让出来；否则前台干等着被限速到 30% 的后台批次
        t0, said = time.time(), 0.0
        try:
            while not j._work.acquire(timeout=1.0):
                waited = time.time() - t0
                if j.log is not None and waited >= LIVE_SAY_FIRST and waited - said >= (LIVE_SAY_EVERY if said else LIVE_SAY_FIRST):
                    said = waited
                    j.log.say(f"      （当场要选，在等后台正在算的那一批模拟让出模拟程序：已经等了 {waited:.0f} 秒）")
            j._sim_cap(j.max_sims or None)     # 这道题最多真算这么多场
            j._check_version()
            if not j.sim.ready:
                # 模拟程序在后台算的时候掉线了（2026-12-22）：拿着锁换一个新的、重绑闸门，接着算这道题
                if not j._revive_sim("没在运行"):
                    raise JudgeDown(f"模拟程序不能用了（{j.sim.status.reason}），也还没有训练数据")
                j._ensure_gate()
                j._gate_mode(True)
        except BaseException:                  # 拿锁之后出任何事都要把锁和信号放回去：以前这里会永久死锁
            try:
                j._sim_cap(None)
            finally:
                j._urgent.clear()
                j._work.release()
            raise
        return self

    def __exit__(self, kind: Any, exc: Any, tb: Any) -> None:
        self.judge._sim_cap(None)
        self.judge._urgent.clear()            # 先清信号再放锁（评审 neon）：否则后台醒来看到信号还亮着，白空转一轮
        try:
            self.judge._gate_mode(False)
        finally:
            self.judge._work.release()
        if kind is not None and issubclass(kind, SimNet):
            raise JudgeDown(str(exc)) from exc
        if kind is not None and issubclass(kind, SimDown):
            raise JudgeDown(f"模拟程序不能用了（{exc}），也还没有训练数据") from exc
