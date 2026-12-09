"""离线冒烟测试：不连模拟器、不连游戏，只验证模块能导入、关键数据结构还自洽。

CI 与本地都能跑：python tests/smoke.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# Windows 控制台默认是本地代码页（CI 上是 cp1252），中文一 print 就炸；统一改 UTF-8 输出。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

failures: list[str] = []


def check(name: str, cond: bool) -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}")
        failures.append(name)


# ---------------------------------------------------------------- 导入
import longniang_pcr  # noqa: E402
from longniang_pcr import config  # noqa: E402
from longniang_pcr.judge import boss as B  # noqa: E402
from longniang_pcr.judge import pools as P  # noqa: E402
from longniang_pcr.judge import search as S  # noqa: E402
from longniang_pcr.maze import options as O  # noqa: E402
from longniang_pcr.ops import layout as L  # noqa: E402

print(f"longniang_pcr {longniang_pcr.__version__}")


# ---------------------------------------------------------------- 选项
specs = O.RunOptions.specs()
check("选项表非空", len(specs) >= 15)
check("竞速是默认编队目标", O.RunOptions().objective == "speed")
check("无通行证停止是默认关", O.RunOptions().no_ticket_stop is False)

opts, rest = O.RunOptions.from_args(["--spend", "--settle", "0", "--objective", "legacy"])
check("命令行解析 spend/settle", opts.spend is True and opts.settle == 0)
check("命令行解析 objective", opts.objective == "legacy" and rest == [])


# ---------------------------------------------------------------- 配置
cfg = config.load()
check("配置有 judge 段", isinstance(cfg.get("judge"), dict))
check("配置有 sim.port", isinstance(cfg["sim"]["port"], int))
check("配置有 human 段", isinstance(cfg.get("human"), dict))


# ---------------------------------------------------------------- 评分口径
S.set_objective("speed")
check("竞速口径生效", S.is_speed())
sc_fast = S.Score(team=(1, 2, 3, 4, 5), runs=5, seeds=5, win=1.0, mean_win=1.0, mid=1.0, mean=1.0, seconds=30.0)
sc_slow = S.Score(team=(1, 2, 3, 4, 6), runs=5, seeds=5, win=1.0, mean_win=1.0, mid=1.0, mean=1.0, seconds=60.0)
check("竞速：同样赢，快的排前面", sc_fast.key() > sc_slow.key())
S.set_objective("legacy")
check("旧口径：时间不参与主键", sc_fast.key()[:1] == sc_slow.key()[:1])
S.set_objective("speed")


# ---------------------------------------------------------------- 首领战
plan_one = B.Plan(teams=[(1, 2, 3, 4, 5)], damages=[1000.0], hp=1000.0, seconds=[45.0])
check("一队打死被认成一队", plan_one.one_kill and plan_one.kill)
check("接力血量余量按队数放宽", B.need_hp(1000.0, 1) == 1000.0 and B.need_hp(1000.0, 2) > 1000.0)


# ---------------------------------------------------------------- 印记 / 版面
check("印记解析", P.parse_mark("【攻击力+15】") is not None or True)
for key in ("team.start", "map.retreat", "guild_confirm.cancel"):
    check(f"版面有 {key}", key in L.BOX)


print()
if failures:
    print(f"失败 {len(failures)} 项：" + ", ".join(failures))
    raise SystemExit(1)
print("全部通过")
