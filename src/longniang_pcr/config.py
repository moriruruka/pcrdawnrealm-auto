"""设置：config/settings.json。界面上没有的细项才在这里；默认值只在这个文件里定义一次。

文件不存在或缺项时用默认值；随版本发的 settings.json 由 default_file_text() 生成，不另写一份。
界面上的选项（公会排队、使用门票、重开选项……）不在这里，见 options.py。
"""
from __future__ import annotations

import json
from typing import Any

from longniang_pcr import paths

DEFAULTS: dict[str, Any] = {
    "stop_key": "F12",                 # 紧急停止键：F1～F12、PAUSE、END、HOME
    "keep_awake": True,                # 运行期间不让电脑自己睡眠
    "notify": True,                    # 跑完了、停下了，在右下角弹一条通知
    "detail_output": False,            # 窗口里写多细：False 只写干了什么；True 连点在哪个坐标都写（log.txt 里永远是全的）
    # 自动跑的时候玩家自己动手点了模拟器：先停手，等停够 quiet 秒再接着来。match = 模拟器窗口的程序名或标题里带的字
    "hands": {"on": True, "quiet": 12, "match": ["mumu", "nemu", "bluestacks", "hd-player"]},
    "logs": {"keep_laps": 3},          # 运行记录按局存，只留最近这么多局（0 = 不删）。每场战斗的那条记录另外保存，不跟着删
    # unknown_timeout：认不出的画面先等多少秒；unknown_wait：请玩家手动点过去以后最多再等多少秒（0 = 不等，直接停）
    "limits": {"max_taps": 60, "max_seconds": 600, "unknown_timeout": 20, "wait_timeout": 90, "unknown_wait": 1800},
    "maze": {
        "defeat_retries": 2,           # 一场战斗打输以后最多换队重打几次，再输就撤退重开
        "start_coins": 5000,           # 开局时手里的阿尔法金币（选开局三人时地图还没出来，读不到；只影响按金币算的两件公会遗物）
        "battle_timeout": 300,         # 一场战斗最多等多少秒（首领战派几队就乘几）
        "max_restarts": 3,             # 最多重开几次
        "max_restarts_reroll": 20,     # 勾了任何一个重开选项时最多重开几次
        # 「分数上界不够就提前撤」（选项 abort_early=on 时才用；默认 off，observe = 只记日志不改动作）：
        "abort_area_min": 5,           # 从第几层起才允许撤。只有「区域 5 入口」这一处的估算有分辨力
        "abort_area_max": 5,           # 最多在第几层撤；第 5 层之后没有层了
        "abort_p": 0.06,               # 达标概率低于这个数才撤。口径：继续跑剩下的路要花的时间，与重开一局到达标线
                                       # 平均要花的时间大致相等时，撤与不撤期望一样；这里取更早撤的那一端
        "abort_max": 6,                # 连着早撤这么多次就先停（别一直空转）
        "settle_max_tries": 30,        # 勾了「打掉最终首领并结算」又定了分数线：最多允许这么多局没到分
        # 无解就重开（只对勾了的重开选项生效）：勾的硬条件在这张图上根本满足不了时，不凑合走一条不满足的路，
        # 直接撤退重开。只对 hard_restart_areas 里的层生效（默认空 = 关，照老行为凑合走）；hard_restart_max 是一局最多几次。
        # 依据：地图排不出硬条件的对局，过线率明显偏低；早点重开比凑合走一条不满足条件的路省时间。
        # 第 4 层入口看这张图值不值钱：区域 4 的最优路线值 < 这个数就撤退重开（0 = 关）。
        # 实测（2026-12-13，5 局）：区域 4 的路线值 8,127 / 8,127 / 6,083 / 6,083 / 5,883 两头分得很开，
        # 而 1/2/3/5 层几乎不变（2,960 / 5,598 / 4,800 / 7,527）——这是唯一能提前看见的方差。
        # 8,000 以下的局无论商店多好都到不了 51,000；4 层入口撤一次只白跑 12 分钟，比跑到最终首领（24 分钟）便宜一半。
        "gate_area4": 0,
        "hard_restart_areas": "",      # 例 "1,2"：第 1、2 层无解就撤退重开
        "hard_restart_max": 0,         # 一小局最多这样重开几次（0 = 关）
        "unknown_event": "first",      # 没见过的事件："first" 选第 1 项往下走，"ask" 停下交给玩家
        "slot_bet": False,             # 老虎机赢了第一把以后的「再较量一次！」押不押
        "route_values": {},            # 改某种格子的分值，例 {"event": 550}；不写的用 route.TILE_VALUES
        # 勾了重开选项时，「为了满足那条硬条件要少拿多少分」低于这个数就不重开、照着不设条件的最优路线走（0 = 老行为：
        # 条件不满足就重开）。依据：印记格 3 名角色 = 600 分、遗物格 400 分，而重开一次要白跑一分钟；
        # 一分钟按 51,000 分 / 24 分钟折算约等于 2,000 分。
        "shop": {"buy": True, "max_rate": 5.0, "refresh_max": 600},
        "rest_between": [20, 60],      # 连续打几局时，局与局之间歇多少秒（在这两个数之间随机）
        "idle": False,                 # 自动跑的时候偶尔发呆
        "relaunch": True,              # 游戏闪退或卡死时替玩家重新启动游戏再走回迷宫
        "difficulty": 5,               # 打的是哪个难度（模拟按这个难度算；只核对过难度 5）
    },
    # 判断模块：每类问题的时限（秒）。迷宫战热起来以后每秒约算 110～130 场（2026-12-02 本地测试）
    # 快速判断一律 5 秒（原来是龙娘pcr2 的旧数 普通 3 / 首领 10）
    # 2026-12-07 策略调整「发挥最大效能」：judge 里这几项是硬预算（模拟器卡顿、整局被拖长的根子）
    "judge": {"seconds": {"开局": 5, "普通战斗": 5, "极难战斗": 5, "首领战": 5, "选遗物": 5, "选人": 5, "印记": 5, "事件": 5},
              "boss_teams": 3,                           # 首领战最多派几队接力（一队打不死时才用得上）
              # 首领战先只编 1 队、按用时竞速（打得越快金币越多、分越高）；一队打不死才改按几队接力算。
              # 2026-12-08 用户定：一队能通关就别组 2、3 队——编一队要多点 5 张卡、切三遍页签、倒装特别装备，
              # 一次多花 20~40 秒。关掉（false）= 老行为：一上来就按 boss_teams 队接力算。
              "boss_one_team": True,
              "background": True,                        # 等待的空闲时间在后台提前算接下来要打的关
              "max_sims": 600,                           # 每道题最多真算多少场（缓存里查到的不算）；算到就收手、按目前最好的收尾。
                                           # 2026-12-07 从 400 提到 600：400 刚好卡在正常题 100~450 场的上沿，会误伤；
                                           # 600 只是防 2304 场那种暴走的保险丝（满速也就 ~3 秒，外面还有 5 秒墙钟）
              "max_wall": 0,                             # 另外按墙钟再卡一道（秒；0 = 只按上面每类问题的时限）
              "background_sims": 4000,                   # 后台一道「完整判断」最多算多少场
              "background_ratio": 1.0,                   # 后台算多久歇多久（1.0 = 不歇）。2026-12-07 定：Job 速率上限已经是内核级
                                           # 均匀限流，再叠「算 1 秒歇 1 秒」会把后台吞吐腰斩、缓存填不满，到时前台只能满速硬算
              "background_share": 0.3,                   # 后台最多占整机 CPU 三成（Windows Job 对象硬限额）
              "foreground_share": 1.0,                   # 当场答题那几秒放开
              # 判断层的目标与打分口径：
              # objective：speed = 竞速（默认，2026-12-08 用户定）：金币/分数按「剩余秒数」给，越快拿得越多，
              #   所以胜率一样时挑赢得最快的那支（搜索打分里剩余时间放大三倍，输局封顶 0.6）；
              #   legacy = 原来的打分（赢 1+剩余时间比、输 打掉比例×1.0）；robust = 输局封顶 0.85、多种子聚合掺 30% 最差。
              "objective": "speed",
              "robust_eta": 0.3,                         # robust 口径里「最差那一场」占多少（0 = 只看中位）
              "verify_top": 3},                          # 粗筛（1 个种子）之后，前几名补齐 5 个种子再排名（两阶段多保真）
    # PCRCalculator 的模拟程序。server_dir：它的 server 文件夹（或者装它的文件夹）；不写 = 首次设置时下载的那一份
    # persistent_data_path：它自己下载的游戏数据和资源放哪（不写 = 新龙娘pcr 运行目录里的 pcrcalc_data）
    "sim": {"server_dir": "", "port": 18200, "persistent_data_path": "", "ready_timeout": 900},
    # 账号数据里扫不到的：阿尔法强化（黎明界的强化树）这一版还不扫，全部点满了就写 true
    "account": {"alpha_all": False},
    "human": {},                       # 想改拟人化参数就写在这里，名字见 human.py 的 HumanParams
}


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def default_file_text() -> str:
    """刚下载时 config/settings.json 的内容（「重置到初始状态」照着它写回去）。"""
    return json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n"


def load() -> dict[str, Any]:
    f = paths.PROJECT_ROOT / "config" / "settings.json"
    if not f.exists():
        return _merge(DEFAULTS, {})
    try:
        return _merge(DEFAULTS, json.loads(f.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError) as e:
        print(f"  ! config/settings.json 读不了（{type(e).__name__}: {e}），这次先用默认设置")
        return _merge(DEFAULTS, {})


def save_patch(patch: dict[str, Any]) -> None:
    """把几项设置改掉（界面上换模拟程序的文件夹时用）：只改给的那几项，文件里别的不动。"""
    f = paths.PROJECT_ROOT / "config" / "settings.json"
    try:
        cur = json.loads(f.read_text(encoding="utf-8-sig")) if f.exists() else {}
    except (OSError, ValueError):
        cur = {}
    if not isinstance(cur, dict):
        cur = {}
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(_merge(cur, patch), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(f)
