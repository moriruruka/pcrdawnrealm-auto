"""「黎明界迷宫」的选项：只在这里定义一次。界面、命令行、程序内部用同一个名字，默认值也只有这一份。

加一个选项 = 在 RunOptions 里加一个字段；界面的表单、命令行参数、存上次的选择都从字段的说明里生成。
重开选项默认都不勾（用户定的：「不合意就重开」一律由玩家自己开）。
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

from longniang_pcr.maze import guilds
from longniang_pcr.ops import perf as PF

LAPS_MAX = 50
REROLL = "reroll"            # 「不合意就重开」那一组
PERF = "perf"                # 性能档位和判断时间那一组（2026-12-04 12:25 / 12:30 用户要的）；界面放在「更多选项」最上面（15:50 用户定）
PICK = "pick"                # 「更多选项」下半部分、和重开选项放在一起的：选遗物奖励只选高星（15:50 用户定）

# 竞速档（2026-12-08）：实测一局的墙钟里，点击之间的「拟人化等待」占掉一大块——每点一下要等 0.32 秒反应时间
# （tap→see 中位 0.696 秒、see→tap 中位 0.361 秒，481 下点击 ≈ 8.5 分钟），而电脑其实闲得很
# （模拟器 0.3 核、工具 0.3 核）。竞速档只压缩「等待」：反应时间缩到 0.12 秒、去掉疲劳，
# 页面轮询 0.22→0.06 秒、稳定判据 0.25→0.18 秒；按压时长和落点不动（按久了游戏会当成长按）。
RUSH_HUMAN = {"react_median_s": 0.12, "react_sigma": 0.15, "react_min_s": 0.09, "react_max_s": 0.18,
              "think_min_s": 0.10, "think_max_s": 0.35, "fatigue_per_hour": 0.0, "idle_prob": 0.0,
              "between_min_s": 0.05, "between_max_s": 0.12}
# 点得更快（2026-12-08）：实测每下点击前的反应时间中位 0.32 秒、合计 111 秒/局（484 下），
# 而 tap→see 之后的页面变化才是真正的等待。这一档只把反应时间压到下限 0.12 秒，稳定判据（settle）和
# 页面轮询（poll）一律不动——上一次把 settle/poll 一起压（RUSH_*）反而让重看次数从 4.8 涨到 6.0，收益被吃掉。
FAST_HUMAN = {"react_median_s": 0.12, "react_sigma": 0.25, "react_min_s": 0.08, "react_max_s": 0.2,
              "fatigue_per_hour": 0.0, "idle_prob": 0.0}
RUSH_POLL = 0.06
RUSH_SETTLE = 0.18
RUSH_BEAT = 0.22            # 点完一下歇多久：0.35 → 0.22（再短游戏容易没认到这一下，同一处要重点一次）


def _opt(default: Any, label: str, kind: str, remember: bool = True, lo: int = 0, hi: int = 0, note: str = "",
         group: str = "main", choices: tuple[str, ...] = (), extra: dict[str, Any] | None = None) -> Any:
    meta = {"label": label, "kind": kind, "remember": remember, "lo": lo, "hi": hi, "note": note, "group": group,
            "choices": list(choices), **(extra or {})}
    if isinstance(default, list):
        return field(default_factory=lambda: [list(x) for x in default], metadata=meta)
    return field(default=default, metadata=meta)


@dataclass
class RunOptions:
    queue: list = _opt([[guilds.SCORE, 1]], "公会排队", "queue",
                       note="每行一组「公会:局数」，依次打完；「刷分」= 自己挑公会")
    # 通行证是「报酬票」不是「出发票」（2026-12-08 实机确认：0 张也能出发、能打完五个区域，只是结算没奖励）
    # remember=True（2026-12-10 修）：以前是 remember=False，to_dict(remembered_only=True) 会把它丢掉，
    # 于是每次重开界面这一项都回落到默认的「不勾」——用户实测踩到过。
    spend: bool = _opt(False, "打掉最终首领并结算", "bool", remember=True,
                       note="不勾：到首领前停下交给你；勾了：打完自动结算（没票就没奖励）")
    # 默认线 48,000：实测成型局 48,600（角色 47、遗物 22、普通 6、极难 6），没到线的局打掉最终首领等于白花一张票
    settle: int = _opt(48000, "到多少分才结算", "int", lo=0, hi=99999,
                       note="低于分数线会撤退重开，分数不明会停在首领前。设为 0 表示不限分数。")
    resume: bool = _opt(False, "接着打进行中的一局", "bool", remember=False,
                        note="接手前的战斗记录不完整。若设有分数线，到最终首领前将停下等待手动决定。")
    equip: bool = _opt(False, "编完队自动装备特别装备", "bool")
    # 2026-12-06 16:06 用户要的：放在「编完队自动装备特别装备」下面
    keep_team: bool = _opt(False, "普通战斗不换队", "bool",
                           note="满员就直接开打，快但分数略低；输了或极难、首领照常换队")
    recover: bool = _opt(False, "换日或掉线后自动回迷宫", "bool")
    # 通行证是报酬票：0 张也能打完，只是结算三格奖励全 0（2026-12-08 真机结算页确认）
    no_ticket_stop: bool = _opt(False, "无通行证不打并停止", "bool",
                                note="勾选后无通行证或无报酬即退出停止；不勾则零报酬也照常打完")
    score_mode: str = _opt("original", "得分策略", "choice", group=PICK, choices=("original", "steady", "record"),
                           note="咲恋救济院难度 5。稳分兼顾均分和达标。冲榜在二、三层多走事件格，波动可能更大，也可能更慢。")
    peak_score: int = _opt(53000, "冲榜目标", "int", lo=0, hi=99999, group=PICK,
                           note="只影响冲榜时的路线和商店选择。不会改结算线，也不会因没达到这个目标重开。")
    high_star: bool = _opt(False, "遗物奖励只选高星", "bool", group=PICK,
                           note="只在最高星里挑，挑哪件由判断模块定")
    perf: str = _opt(PF.DEFAULT, "性能档位", "choice", choices=PF.LEVELS, group=PERF, extra={"equiv": dict(PF.EQUIV)},
                     note="越高算得越快、越占电脑；调低就把判断秒数加长")
    prior_mode: str = _opt("public", "评分来源", "choice", choices=("public", "mixed", "personal"), group=PERF,
                          note="仅影响候选顺序，最终仍按本账号模拟")
    search_mode: str = _opt("standard", "选队搜索", "choice", choices=("standard", "economy", "onnx_cpu", "onnx_dml"), group=PERF,
                            note="快速模式在小关多次验证后提前结束。ONNX 只为已识别的极难战推荐候选，首领战沿用常规搜索。")
    retry_policy: str = _opt("adaptive", "战斗中备队", "choice", choices=("adaptive", "always"), group=PERF,
                             note="按需时跳过预计能快速全胜的非首领首战")
    think: int = _opt(5, "判断秒数", "int", lo=2, hi=120, group=PERF,
                      note="首领以外每次决策的思考上限，越长越准也越慢")
    boss_think: int = _opt(30, "首领判断秒数", "int", lo=5, hi=600, group=PERF,
                           note="第三层与最终首领的思考上限")
    objective: str = _opt("speed", "编队目标", "choice", choices=("speed", "legacy", "robust"), group=PERF,
                          note="求快多赚金币 / 求稳防翻车 / 沿用旧口径")
    fast_clicks: bool = _opt(False, "点得更快", "bool", group=PERF,
                             note="只把点击前的停顿减半，其余不动；约省 30 秒/局")
    rush: bool = _opt(False, "缩短点击间隔", "bool", group=PERF,
                      note="连稳定判据一起压；画面跟不上就别勾")
    keep_display: bool = _opt(True, "蓝叠跑迷宫时保持亮屏", "bool", group=PERF,
                              note="减少自动熄屏时的截图停滞。任务结束或停止后恢复系统原有的熄屏规则。")
    marks1: bool = _opt(False, "第一层必踩双印记", "bool", note="踩不全两个印记格就重开", group=REROLL)
    shop2: bool = _opt(False, "第二层必避店打极难", "bool", note="没有既避开商店又经过极难的路就重开", group=REROLL)
    boss3: bool = _opt(False, "第三层首领限一队过", "bool", note="只用一队，打满次数不过就重开", group=REROLL)
    ex4: bool = _opt(False, "第四层必走双极难", "bool", note="两个极难走不全就重开", group=REROLL)
    # 2026-12-10 加：「这局分数上界都到不了分数线就别硬跑」。默认 observe：只算、只记日志，一个动作都不改。
    # 依据：51,000 线大约四成能过，废局要跑到最终首领前才知道，白花二十多分钟；
    # 早撤能把这部分时间换成别的对局，单位时间产出明显更高。
    # 默认只记数据（observe），不改任何动作。
    # 判据是「达标概率 < abort_p」：投影先扣掉按层的系统偏差（score.RESID），
    # 再用 t 预测分布算概率（score.p_clear）；门槛取「继续跑剩下的路」与「重开一局」期望相当时的那一点。
    abort_early: str = _opt("observe", "分数上界不够就提前撤", "choice", choices=("off", "observe", "on"), group=REROLL,
                            note="关闭时不算，观察时只记日志。开启后，原有策略按下方判据撤退。稳分和冲榜在咲恋难度 5 的第五层会先走完可变格，只在复核上限仍不够时撤退。")
    # 2026-12-11 用户要「两种判决都留下，交给用户选」：prob = 到线把握低于 abort_p 就撤（有分辨力，默认）；
    # ub = 连悲观上界都不到分数线才撤（只在铁定废的局触发，几乎不误伤，但救不了「估分 50,000、线 51,000」这种）。
    abort_rule: str = _opt("prob", "提前撤退的判据", "choice", choices=("prob", "ub"), group=REROLL,
                           note="原有策略按概率时默认低于 6% 就撤，按上界时要连乐观估分都不到线才撤。两种判据都不会按冲榜目标撤退。")
    pause: int = _opt(0, "测试用：回到地图就停（1 = 这次打完一场以后；2 = 一到地图就停；3 = 同 1，另外每场开打前等你回答 y）", "int",
                      remember=False, lo=0, hi=3,
                      group="dev", note="只在测试版起作用（有 tools\\dev 文件夹）；界面不画这一项，测试时从接口传")

    # ---- 从字段说明里生成的各种写法 ----
    @classmethod
    def specs(cls) -> list[dict[str, Any]]:
        """每个选项一条 {key, label, kind, default, remember, lo, hi, note}：界面的表单照它画。"""
        blank = cls()
        return [dict(f.metadata, key=f.name, default=getattr(blank, f.name)) for f in fields(cls)]

    def any_reroll(self) -> bool:
        return any(getattr(self, k) for k in REROLL_KEYS)

    def reroll_fields(self) -> list[Any]:
        """四个重开选项的字段（界面和开工前的说明照它列）。只认勾选类，abort_early 那种三档选择不算重开选项。"""
        return [f for f in fields(self) if f.name in REROLL_KEYS]

    def laps(self) -> int:
        return sum(n for _g, n in self.queue)

    def apply_tuning(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """竞速档：把拟人化等待和页面轮询压短（只往快的方向改，设置文件里更快的值保持不动）。"""
        if self.fast_clicks:
            cfg["human"] = {**(cfg.get("human") or {}), **FAST_HUMAN}
        if not self.rush:
            return cfg
        cfg["human"] = {**(cfg.get("human") or {}), **RUSH_HUMAN}      # 竞速给的几项盖过设置文件（勾了竞速就是奔着最快）
        lim = dict(cfg.get("limits") or {})
        lim["poll"] = min(float(lim.get("poll", 0.22) or 0.22), RUSH_POLL)
        lim["settle"] = min(float(lim.get("settle", 0.25) or 0.25), RUSH_SETTLE)
        cfg["limits"] = lim
        return cfg

    def judge_seconds(self) -> dict[str, float]:
        """判断模块每类题的时限（覆盖设置里的 judge.seconds）：首领战用「首领判断时间」，别的都用「判断时间」。"""
        out = {k: float(self.think) for k in THINK_KINDS}
        out["首领战"] = float(self.boss_think)
        return out

    def to_dict(self, remembered_only: bool = False) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self) if f.metadata["remember"] or not remembered_only}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RunOptions":
        """从界面或存下来的选择读。不认识的键不要；值不对的用默认值。"""
        out = cls()
        for f in fields(cls):
            if f.name in (data or {}):
                setattr(out, f.name, _clean(f, data[f.name], getattr(out, f.name)))
        return out

    def to_args(self) -> list[str]:
        """→ 命令行参数（界面启动子进程时用）。和默认值一样的不写。"""
        blank, out = type(self)(), []
        for f in fields(self):
            v = getattr(self, f.name)
            if v == getattr(blank, f.name):
                continue
            if f.metadata["kind"] == "bool":
                out.append(f"--{f.name}" if v else f"--no-{f.name}")
            elif f.metadata["kind"] == "queue":
                out += [f"--{f.name}", queue_text(v)]
            else:
                out += [f"--{f.name}", str(v)]
        return out

    @classmethod
    def from_args(cls, argv: list[str]) -> tuple["RunOptions", list[str]]:
        """命令行参数 → (选项, 没用上的参数)。"""
        data, rest, i = {}, [], 0
        by_name = {f.name: f for f in fields(cls)}
        while i < len(argv):
            name = argv[i][2:] if argv[i].startswith("--") else ""
            f = by_name.get(name)
            if f is None and name.startswith("no-"):
                flag = by_name.get(name[3:])
                if flag is not None and flag.metadata["kind"] == "bool":
                    data[flag.name] = False
                    i += 1
                    continue
            if f is None:
                rest.append(argv[i])
                i += 1
            elif f.metadata["kind"] == "bool":
                data[name] = True
                i += 1
            else:
                data[name] = argv[i + 1] if i + 1 < len(argv) else ""
                i += 2
        return cls.from_dict(data), rest


def queue_text(queue: list) -> str:
    return ",".join(f"{g}:{n}" for g, n in queue)


def parse_queue(value: Any) -> list[list]:
    """排队表：[["咲恋救济院", 3], ["刷分", 5]]，或者写成 "咲恋救济院:3,刷分:5"。认不出的公会、不是正数的局数那一行不要。"""
    rows = value
    if isinstance(value, str):
        rows = [part.replace("：", ":").split(":") for part in value.replace("，", ",").split(",") if part.strip()]
    out: list[list] = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or not row:
            continue
        name = str(row[0]).strip()
        guild = guilds.SCORE if name == guilds.SCORE else guilds.canon(name)
        try:
            n = int(row[1]) if len(row) > 1 else 1
        except (TypeError, ValueError):
            continue
        if guild and n > 0:
            out.append([guild, min(n, LAPS_MAX)])
    return out


def _clean(f: Any, value: Any, default: Any) -> Any:
    kind, meta = f.metadata["kind"], f.metadata
    if kind == "bool":
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if kind == "int":
        try:
            return min(max(int(value), meta["lo"]), meta["hi"])
        except (TypeError, ValueError):
            return default
    if kind == "queue":
        return parse_queue(value) or default
    if kind == "choice":
        v = str(value).strip()
        return v if v in meta["choices"] else default
    return value


# 只认勾选类（bool）：abort_early 这类「三档选择」也在这一组里显示，但它不是「重开选项」，
# 不能把 any_reroll() 打开（那会把最多重开次数从 max_restarts 换成 max_restarts_reroll）。
REROLL_KEYS = tuple(f.name for f in fields(RunOptions) if f.metadata["group"] == REROLL and f.metadata["kind"] == "bool")
THINK_KINDS = ("开局", "普通战斗", "极难战斗", "选遗物", "选人", "印记", "事件")     # 「判断时间」管的这几类（首领战另算）
