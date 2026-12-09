"""黎明界自动工具：在 MuMu 模拟器上模拟真人操作的公主连结国服工具（黎明界迷宫）。战斗模拟全部交给 PCRCalculator 的模拟程序。"""
from __future__ import annotations

import os as _os

# ---------------------------------------------------------------- BLAS 线程数（2026-12-07 实测）
# 判断模块的高斯过程只解 48~144 阶的小矩阵，numpy 默认的 OpenBLAS 会把 24 个线程全叫起来，
# 每个线程都在自旋等锁：一道 3 秒的题实测 **43.8 核·秒 / 4.5 秒墙钟**（CPU/墙钟 8 倍），
# 而同一道题把 OpenBLAS 限成 1 线程只要 **0.08 核·秒 / 0.07 秒**——快 500 倍，
# 而且不再和蓝叠抢那 4 个 vCPU（这就是「后台计算让模拟器个位数帧率」的真凶）。
# 小矩阵用不着多线程，这里在 numpy 被 import 之前先把线程数钉住；用户自己设过的环境变量不动。
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    _os.environ.setdefault(_k, "1")

__version__ = "1.10"
