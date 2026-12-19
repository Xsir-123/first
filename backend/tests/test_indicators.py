# -*- coding: utf-8 -*-
import numpy as np
import pandas as pd
import pytest

from app.indicators import compute_indicators, latest_features


def make_df(n=120, drift=0.003, adj=1.0):
    dates = pd.bdate_range("2025-01-02", periods=n).strftime("%Y-%m-%d").tolist()
    close = 100.0
    rows = []
    prev = close
    for i, d in enumerate(dates):
        close = close * (1 + drift) + np.sin(i / 7.0) * 0.3
        o = prev * 1.001
        h = max(o, close) * 1.01
        l = min(o, close) * 0.99
        vol = 1_000_000 * (1 + 0.1 * (i % 5))
        rows.append({
            "trade_date": d, "open": o, "high": h, "low": l, "close": close, "pre_close": prev,
            "volume": vol, "amount": vol * close, "pct_chg": (close / prev - 1) * 100,
            "turnover_rate": 1.5, "adj_factor": adj,
        })
        prev = close
    return pd.DataFrame(rows)


def test_indicators_basic():
    df = make_df(120)
    out = compute_indicators(df)
    assert len(out) == 120
    last = out.iloc[-1]
    assert not pd.isna(last["ma5"]) and not pd.isna(last["ma60"])
    assert last["ma5"] > last["ma60"] or last["ma5"] < last["ma60"]  # 只要存在数值即可
    assert 0 <= last["rsi6"] <= 100 and 0 <= last["rsi14"] <= 100
    assert last["atr"] > 0
    assert 0 <= last["kdj_k"] <= 100 and 0 <= last["kdj_d"] <= 100
    assert not pd.isna(last["dif"]) and not pd.isna(last["dea"])
    assert last["boll_upper"] >= last["boll_lower"]
    assert last["vol_ma5"] > 0 and last["vol_ratio"] > 0

    feats = latest_features(out)
    assert feats["data_rows"] == 120
    assert feats["ma20"] is not None and feats["ma60"] is not None
    assert "ma_bull" in feats and "ma_bear" in feats


def test_indicators_use_adjusted_price():
    raw = make_df(100)
    raw["adj_factor"] = 2.0
    out = compute_indicators(raw)
    # 前复权价 = raw * adj_factor
    assert out["adj_close"].iloc[-1] == pytest.approx(raw["close"].iloc[-1] * 2.0, rel=1e-6)
    assert out["ma5"].iloc[-1] == pytest.approx(out["adj_close"].iloc[-5:].mean(), rel=1e-6)


def test_insufficient_history_still_computes():
    out = compute_indicators(make_df(30))
    feats = latest_features(out)
    assert feats["data_rows"] == 30
    assert feats["ma60"] is None
    assert feats["ma20"] is not None
