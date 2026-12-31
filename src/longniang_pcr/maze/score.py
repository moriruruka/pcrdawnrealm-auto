"""分数公式（纯计算）。

难度 5 的最终分数（那局录制的 RESULT 页逐项核对过，49,800 分一分不差）：
    2.0 ×（100×走过的格数 + 500×区域数 + 100×角色数 + 200×遗物数 + 100×普通战场数 + 1000×极难战场数 + 1500×首领数）
其中“角色数”“遗物数”就是地图左下角那两个数字；事件里打的斗技场不算普通战 / 极难战。
"""
from __future__ import annotations

FULL_TILES = 31          # 一整局的格数：5 + 6 + 6 + 7 + 7，最后一格是最终首领
FULL_AREAS = 5
FULL_BOSSES = 2
MULT = {5: 2.0}          # 难度 → 倍率（只核对过难度 5）


def score(tiles: int, areas: int, chars: int, relics: int, normal: int, extreme: int, bosses: int, difficulty: int = 5) -> int:
    base = 100 * tiles + 500 * areas + 100 * chars + 200 * relics + 100 * normal + 1000 * extreme + 1500 * bosses
    return int(round(MULT.get(difficulty, 2.0) * base))


def score_if_cleared(chars: int, relics: int, normal: int, extreme: int, difficulty: int = 5) -> int:
    """站在最终首领跟前时：把最终首领打掉的话，最终分数是多少（最终首领本身不再给角色和遗物）。"""
    return score(FULL_TILES, FULL_AREAS, chars, relics, normal, extreme, FULL_BOSSES, difficulty)


# ---------------------------------------------------------------- 走到一半时的估分
# 2026-12-10 加：站在某一层入口，按平均产出估这局最后能到多少分（用来记「效率」，也为将来的「上界不够就提前撤」打底）。
# 系数来源：6 局全量 move_type 记录（每层第 0 格 → 这一层最后一格的平均增量），
# 校验：用它在每层入口估分，与真实最终分的偏差均值 +0.3（无系统偏差），标准差按层 360~720。
# 数据多了（每次跑都会写 ceiling 事件）应当重算这张表：AREA_GAIN 与 AREA_SD 一起换。
AREA_GAIN = (                       # (Δ角色, Δ遗物, Δ普通战, Δ极难战)：走完这一层平均多拿多少
    (7.83, 1.00, 2.00, 0.00),       # 区域 1（5 格）
    (7.67, 3.00, 1.00, 1.00),       # 区域 2（6 格）
    (13.50, 7.50, 1.00, 1.00),      # 区域 3（6 格，商店）
    (10.83, 2.83, 1.00, 2.00),      # 区域 4（7 格）
    (9.00, 9.67, 1.00, 2.00),       # 区域 5（7 格）
)
# 估分偏差的标准差（站在第几层入口）。口径：样本标准差（ddof=1）。
# 标定脚本当时用的是总体标准差 pstdev（ddof=0），n=6 时要乘 √(6/5)=1.0954 才是一致估计，所以这里是换算过的值。
# 2026-12-10 neon 复核：n=6（df=5）的单侧 95% 预测系数是 t(0.95,5)·√(1+1/6) = 2.18，不是 2.0。
AREA_SD = (784, 715, 786, 543, 393)
K_PRED = 2.18             # 预测上界系数（见上：t 分位 + 预测区间，n=6 时）


def project(chars: int, relics: int, normal: int, extreme: int, area: int, difficulty: int = 5) -> int:
    """站在第 area 层入口（还没走这一层的格子）：按每层平均产出，估这局最后能得多少分。
    chars / relics / normal / extreme 是「现在已经拿到的」。"""
    # 2026-12-10 neon 复核：不能先逐项 round 再算分。剩余 Δ遗物 可能是 .5（区域 4 入口 2.83+9.67=12.50），
    # Python 银行家舍入会让 10 进成 10、11 进成 11 之类的奇偶跳变，凭空多出 / 少掉 400 分。改成累加浮点、最后只 round 一次。
    c, r, n, e = float(chars), float(relics), float(normal), float(extreme)
    for i in range(max(0, int(area)) - 1, len(AREA_GAIN)):
        dc, dr, dn, de = AREA_GAIN[i]
        c, r, n, e = c + dc, r + dr, n + dn, e + de
    base = (100 * FULL_TILES + 500 * FULL_AREAS + 100 * c + 200 * r + 100 * n + 1000 * e
            + 1500 * FULL_BOSSES)
    return int(round(MULT.get(difficulty, 2.0) * base))


def ceiling(chars: int, relics: int, normal: int, extreme: int, area: int, k: float = K_PRED,
            difficulty: int = 5) -> int:
    """这局分数的乐观上界 = 估分 + k 个标准差（默认 K_PRED=2.18，对应 n=6 的单侧 95% 预测上界）。
    用「上界 < 分数线」判这局没救，只会漏撤、不会误撤（k 越大越保守）。
    注意：这个判据等价于「达标概率 < 2.5% 才撤」，很钝，适合只想「几乎没救才撤」的用法。"""
    sd = AREA_SD[min(max(int(area), 1), len(AREA_SD)) - 1]
    return int(round(project(chars, relics, normal, extreme, area, difficulty) + k * sd))


# ---------------------------------------------------------------- 达标概率（2026-12-11 sol 复核后加，2026-12-12 重标定）
# 实测残差（proj − 真分）的均值与样本标准差，按层（区域 2..5）。
# 样本：2026-12-11 的 5 局（含 redo 局；redo 局也用来标定「投影准不准」），标定脚本 _probe/fit_resid.py。
# 残差为正 = 投影偏高。sol 的结论：先扣掉每层均值做点预测，再用 Student t 的预测分布算达标概率。
RESID_MEAN = (480, 626, 406, 308)       # 区 2 / 3 / 4 / 5
RESID_SD = (1375, 1621, 1330, 654)      # 同样是区 2..5，样本标准差
RESID_N = 5                             # 参与标定的局数；df = N − 1
import math as _math


def _betacf(a: float, b: float, x: float) -> float:
    """正则化不完全 Beta 的连分式（Lentz 法）——为了不引 scipy。"""
    MAXIT, EPS, FPMIN = 200, 3e-12, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < EPS:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = _math.lgamma(a + b) - _math.lgamma(a) - _math.lgamma(b)
    front = _math.exp(lbeta + a * _math.log(x) + b * _math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _t_cdf(t: float, df: int) -> float:
    """Student t 的 CDF（df 已知，正数）。"""
    x = df / (df + t * t)
    p = 0.5 * _betainc(df / 2.0, 0.5, x)
    return 1.0 - p if t > 0 else p


def _t_crit95(df: int) -> float:
    """单侧 95% 的 t 分位（二分，够用且不引 scipy）。"""
    lo, hi = 0.0, 100.0
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if _t_cdf(mid, df) < 0.95:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _resid(area: int) -> tuple[int, int]:
    i = min(max(int(area), 2), 5) - 2
    return RESID_MEAN[i], RESID_SD[i]


def lower_bound(chars: int, relics: int, normal: int, extreme: int, area: int, difficulty: int = 5) -> int:
    """扣掉按层系统偏差之后的**悲观下界**（单侧 95% 预测下界）：这局大概至少能拿到这么多分。
    比 ceiling() 好用：ceiling 是乐观上界，只会漏撤；这个可以拿来判「基本没救了」。"""
    mean, sd = _resid(area)
    k = _t_crit95(max(1, RESID_N - 1)) * _math.sqrt(1.0 + 1.0 / max(1, RESID_N))
    return int(round(project(chars, relics, normal, extreme, area, difficulty) - mean - k * sd))


def p_clear(chars: int, relics: int, normal: int, extreme: int, area: int, want: int, difficulty: int = 5) -> float:
    """站在第 area 层入口，这局最终能到 want 分的概率（扣掉系统偏差的点预测 + t 预测分布）。"""
    if want <= 0 or int(area) < 2:
        return 1.0
    mean, sd = _resid(area)
    yhat = project(chars, relics, normal, extreme, area, difficulty) - mean
    if sd <= 0:
        return 1.0 if yhat >= want else 0.0
    # P(Y ≥ want) = F_t((Ŷ − want)/(s·√(1+1/n)))，F 已经是从 −∞ 积到 t 的概率
    return max(0.0, min(1.0, _t_cdf((yhat - want) / (sd * _math.sqrt(1.0 + 1.0 / max(1, RESID_N))), max(1, RESID_N - 1))))

def per_hour(points: int | None, seconds: float) -> int | None:
    """一局的结算分折算成「每小时多少分」（seconds 是一局的墙钟秒数）。挑分数线、比两种打法就用它。"""
    if points is None or not seconds or seconds <= 0:
        return None
    return int(round(points * 3600.0 / seconds))


TARGET = 50000           # 计划里高分向攻略说的那条线（“稳定 5 万以上”）


def shortfall(points: int, target: int = TARGET, difficulty: int = 5) -> str:
    """离目标分数还差多少，折成“几个遗物 / 几名角色”好懂一点。够了就说超出多少。"""
    gap = target - int(points)
    if gap <= 0:
        return f"比 {target:,} 多 {-gap:,} 分"
    m = MULT.get(difficulty, 2.0)
    relics, chars = -(-gap // int(200 * m)), -(-gap // int(100 * m))       # 向上取整
    return f"离 {target:,} 还差 {gap:,} 分（相当于再多 {relics} 个遗物，或者 {chars} 名角色）"
