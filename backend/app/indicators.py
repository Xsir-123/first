# -*- coding: utf-8 -*-
"""技术指标计算（纯 pandas/numpy，无 TA-Lib 依赖）。

口径约定：
- 所有技术指标使用“前复权”价格（raw price * adj_factor），避免除权跳空导致均线/形态失真；
- 原始行情（daily_quote）保留不复权价，模拟交易按原始收盘价撮合；
- 指标值若为 NaN 统一转 None，便于 JSON 输出。
"""
from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np
import pandas as pd

INDICATOR_COLS = [
    "ma5", "ma10", "ma20", "ma60",
    "dif", "dea", "macd",
    "kdj_k", "kdj_d", "kdj_j",
    "rsi6", "rsi14",
    "boll_upper", "boll_mid", "boll_lower",
    "atr",
    "vol_ma5", "vol_ma20", "vol_ratio",
    "ret20", "bias20",
    "hh20_prev", "ll20_prev", "hh60", "ll60",
    "adj_close",
]


def _sma_cn(series: pd.Series, n: int, m: int = 1, init: float = 50.0) -> pd.Series:
    """通达信/同花顺风格 SMA(X,N,M): Y = (M*X + (N-M)*Y_prev) / N。"""
    arr = series.astype(float).to_numpy()
    out = np.empty(len(arr), dtype=float)
    y = init
    for i, x in enumerate(arr):
        if np.isnan(x):
            out[i] = np.nan
            continue
        y = (m * x + (n - m) * y) / n
        out[i] = y
    return pd.Series(out, index=series.index)


def _rsi(close: pd.Series, n: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    avg_loss = loss.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - 100.0 / (1.0 + rs)
    rsi = rsi.where(avg_loss != 0, 100.0)
    rsi = rsi.where(avg_gain != 0, 0.0)
    return rsi


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """输入含 open/high/low/close/volume 等列的日线 DataFrame，返回追加指标列的新 DataFrame。"""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=["trade_date"] + INDICATOR_COLS)
    out = df.copy().reset_index(drop=True)
    for c in ("open", "high", "low", "close", "volume", "adj_factor"):
        if c not in out.columns:
            out[c] = np.nan
        out[c] = pd.to_numeric(out[c], errors="coerce")
    adj = out["adj_factor"].fillna(1.0).replace(0.0, 1.0)
    a_close = out["close"] * adj
    a_open = out["open"] * adj
    a_high = out["high"] * adj
    a_low = out["low"] * adj
    out["adj_close"] = a_close

    # --- 均线 ---
    for n in (5, 10, 20, 60):
        out[f"ma{n}"] = a_close.rolling(n, min_periods=n).mean()

    # --- MACD (12,26,9) ---
    ema12 = a_close.ewm(span=12, adjust=False).mean()
    ema26 = a_close.ewm(span=26, adjust=False).mean()
    out["dif"] = ema12 - ema26
    out["dea"] = out["dif"].ewm(span=9, adjust=False).mean()
    out["macd"] = (out["dif"] - out["dea"]) * 2.0

    # --- KDJ (9,3,3) ---
    low9 = a_low.rolling(9, min_periods=1).min()
    high9 = a_high.rolling(9, min_periods=1).max()
    denom = (high9 - low9).replace(0.0, np.nan)
    rsv = ((a_close - low9) / denom * 100.0).clip(0.0, 100.0).fillna(50.0)
    out["kdj_k"] = _sma_cn(rsv, 3, 1, 50.0)
    out["kdj_d"] = _sma_cn(out["kdj_k"], 3, 1, 50.0)
    out["kdj_j"] = 3.0 * out["kdj_k"] - 2.0 * out["kdj_d"]

    # --- RSI ---
    out["rsi6"] = _rsi(a_close, 6)
    out["rsi14"] = _rsi(a_close, 14)

    # --- BOLL (20, 2) ---
    mid = a_close.rolling(20, min_periods=20).mean()
    std = a_close.rolling(20, min_periods=20).std(ddof=0)
    out["boll_mid"] = mid
    out["boll_upper"] = mid + 2.0 * std
    out["boll_lower"] = mid - 2.0 * std

    # --- ATR (14) ---
    prev_close = out["close"].shift(1) * adj  # 前一日前复权收盘
    tr = pd.concat(
        [(a_high - a_low), (a_high - prev_close).abs(), (a_low - prev_close).abs()], axis=1
    ).max(axis=1)
    out["atr"] = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()

    # --- 量能 ---
    vol = out["volume"].astype(float)
    out["vol_ma5"] = vol.rolling(5, min_periods=5).mean()
    out["vol_ma20"] = vol.rolling(20, min_periods=20).mean()
    out["vol_ratio"] = vol / out["vol_ma5"].replace(0.0, np.nan)

    # --- 动量 / 位置 / 关键位 ---
    out["ret20"] = (a_close / a_close.shift(20) - 1.0) * 100.0
    out["bias20"] = (a_close / out["ma20"].replace(0.0, np.nan) - 1.0) * 100.0
    out["hh20_prev"] = a_high.shift(1).rolling(20, min_periods=20).max()
    out["ll20_prev"] = a_low.shift(1).rolling(20, min_periods=20).min()
    out["hh60"] = a_high.rolling(60, min_periods=60).max()
    out["ll60"] = a_low.rolling(60, min_periods=60).min()

    # --- pct_chg / turnover 若缺则补 ---
    if "pct_chg" not in out.columns or out["pct_chg"].isna().all():
        out["pct_chg"] = out["close"].pct_change() * 100.0
    if "turnover_rate" not in out.columns:
        out["turnover_rate"] = np.nan
    return out


def _num(v: Any, ndigits: int = 4) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, ndigits)


def latest_features(df_ind: pd.DataFrame) -> dict:
    """取最后一行特征，统一为 Python float/None。"""
    if df_ind is None or len(df_ind) == 0:
        return {"data_rows": 0}
    row = df_ind.iloc[-1]
    feats = {"trade_date": str(row.get("trade_date", "")), "data_rows": int(len(df_ind))}
    keys = [
        "open", "high", "low", "close", "pre_close", "volume", "amount", "pct_chg", "turnover_rate",
        "adj_factor", "adj_close",
    ] + INDICATOR_COLS
    for k in keys:
        if k in row.index:
            feats[k] = _num(row[k], 4)
        else:
            feats[k] = None
    # 布尔/派生量
    feats["ma_bull"] = bool(
        feats.get("ma5") is not None and feats.get("ma10") is not None and feats.get("ma20") is not None
        and feats["ma5"] > feats["ma10"] > feats["ma20"]
    )
    feats["ma_bear"] = bool(
        feats.get("ma5") is not None and feats.get("ma10") is not None and feats.get("ma20") is not None
        and feats["ma5"] < feats["ma10"] < feats["ma20"]
    )
    return feats


def features_for_paper(df_ind: pd.DataFrame) -> dict:
    """给回测/模拟用的轻量特征（同样取最后一行）。"""
    return latest_features(df_ind)
