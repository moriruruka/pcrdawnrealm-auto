"""只启动本地战斗计算，不连接游戏。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from longniang_pcr import config
from longniang_pcr.account import profiles
from longniang_pcr.account.store import Account
from longniang_pcr.judge.personal import read, train
from longniang_pcr.ops import perf
from longniang_pcr.ops.stop import HotkeyWatcher, StopFlag, Stopped
from longniang_pcr.sim.simulator import Simulator


def main():
    cfg = config.load()
    acc = Account.load(profiles.active_path(ROOT))
    if acc is None or not acc.units:
        raise RuntimeError("请先扫描账号练度")
    stop = StopFlag()
    watch = HotkeyWatcher(stop, cfg.get("stop_key", "F12")).start()
    sim, gate = Simulator(cfg), None
    try:
        if not sim.start():
            raise RuntimeError(sim.status.reason)
        difficulty = int(cfg["maze"]["difficulty"])
        if read(ROOT, sim, acc, difficulty):
            print("这份练度和国服数据已经有完整评分，无需重算。", flush=True)
            return
        gate = perf.Gate(sim.status.pid)
        if not gate.set_rate(0.20):
            perf.apply(sim.status.pid, "低")
        if sim.status.warm != sim.warm_key(acc):
            if not sim.warm_up(acc, difficulty, stop=stop.is_set):
                stop.check()
                raise RuntimeError("模拟预热未完成")
        train(ROOT, sim, acc, difficulty, stop, lambda s: print(s, flush=True))
    except Stopped:
        print("已停止，下次从最后完成的关卡继续。")
    finally:
        watch.close()
        if gate:
            gate.close()
        sim.close()


if __name__ == "__main__":
    main()
