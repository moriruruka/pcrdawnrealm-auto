"""独立运行推断后端，避免 DirectML 与 OCR 的 ONNX Runtime 混用。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "vendor" / "LimingjieNN"
DML = ROOT / "runtime" / "accelerators" / "directml"


def emit(**data):
    print(json.dumps(data, ensure_ascii=False, allow_nan=False), flush=True)


def load(mode):
    os.environ["OPENBLAS_NUM_THREADS"] = os.environ["OMP_NUM_THREADS"] = "1"
    manifest = json.loads((ROOT/"desktop/nn-files.json").read_text("utf-8"))
    for name, expected in manifest.items():
        file = DATA / name
        if not file.resolve().is_relative_to(DATA.resolve()) or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
            raise ValueError("模型或预处理文件不匹配 " + name)
    if mode == "onnx_dml" and DML.is_dir():
        sys.path.insert(0, str(DML))
    sys.path.insert(0, str(ROOT/"src"))
    from longniang_pcr.judge.nn_model import Towers, ort
    if mode == "onnx_dml" and "DmlExecutionProvider" in ort.get_available_providers():
        try:
            return Towers(DATA, "DmlExecutionProvider")
        except Exception as e:
            print("DirectML 不可用，改用 CPU。", str(e)[:170], file=sys.stderr)
    return Towers(DATA)


def rank(net, x):
    q = net.c.quests.get(x["qid"])
    if not q or q.enemy_ids != x["enemies"] or q.wave_total_hp != x["hp"] or q.limit_time != x["time"]:
        raise ValueError("敌人或关卡版本不匹配")
    if x["difficulty"] != 5 or not set(x["roster"]) <= net.c.units.keys() or not set(x["relics"]) <= net.c.relics.keys():
        raise ValueError("当前难度、角色或遗物不在模型范围")
    order, ms = net.rank(SimpleNamespace(**x), x["qid"], random.Random(x["seed"]))
    return order[:9], round(ms, 2)


def main():
    try:
        model = load(sys.argv[1])
        # 首次较大批次的图编译在工作进程启动阶段完成，避免占掉第一场的选队预算。
        if "DmlExecutionProvider" in model.golden["provider"]:
            qid = next(iter(model.c.quests))
            warm = SimpleNamespace(roster=sorted(model.c.units)[:20], relics=[], coins=2000)
            model.rank(warm, qid, random.Random(1))
        emit(ready=True, **model.golden)
    except Exception as exc:
        emit(ready=False, reason=str(exc)[:220])
        return 2
    for line in sys.stdin:
        try:
            x = json.loads(line)
            teams, ms = rank(model, x)
            emit(teams=teams, ms=ms)
        except Exception as exc:
            emit(teams=[], reason=str(exc)[:160])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
