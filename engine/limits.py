#!/usr/bin/env python3
"""涨停价统一实现：A 股按"四舍五入到分"（round half up），不是 Python 的 banker's rounding。
实测：用 round() 会有 0.6% 的样本差一分钱，足以让"是否封板"判断出错。
"""
import math

LIMIT_PCT = {"300": 0.20, "301": 0.20, "688": 0.20}
BSE_PREFIX = ("43", "83", "87", "92")

def pct_of(code, is_st: bool = False):
    if is_st:
        return 0.05
    if code[:2] in BSE_PREFIX:
        return 0.30
    return LIMIT_PCT.get(code[:3], 0.10)

def limit_price(pre, code, is_st: bool = False):
    """涨停价（四舍五入到 0.01）。"""
    if not pre or pre <= 0: return None
    raw = pre * (1 + pct_of(code, is_st=is_st))
    return math.floor(raw * 100 + 0.5) / 100

def limit_down(pre, code, is_st: bool = False):
    if not pre or pre <= 0: return None
    raw = pre * (1 - pct_of(code, is_st=is_st))
    return math.floor(raw * 100 + 0.5) / 100

def is_sealed(close, pre, code, tol=0.001, is_st: bool = False):
    """收盘是否封在涨停。"""
    lp = limit_price(pre, code, is_st=is_st)
    return lp is not None and close >= lp - tol
