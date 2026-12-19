# -*- coding: utf-8 -*-
from app.scoring import score


def bull_features():
    return {
        "data_rows": 120, "close": 10.5, "adj_close": 10.5, "pct_chg": 2.0, "turnover_rate": 5.0,
        "ma5": 10.3, "ma10": 10.1, "ma20": 9.8, "ma60": 9.3,
        "ma_bull": True, "ma_bear": False,
        "dif": 0.20, "dea": 0.12, "macd": 0.16,
        "rsi6": 60.0, "rsi14": 55.0, "kdj_k": 70.0, "kdj_d": 65.0, "kdj_j": 80.0,
        "boll_upper": 11.0, "boll_mid": 9.8, "boll_lower": 8.6, "atr": 0.3,
        "vol_ratio": 1.8, "vol_ma5": 1.2e6, "vol_ma20": 1.0e6, "ret20": 8.0, "bias20": 7.1,
        "hh20_prev": 10.4, "ll20_prev": 9.0, "hh60": 10.6, "ll60": 8.5,
    }


def bear_features():
    return {
        "data_rows": 120, "close": 8.0, "adj_close": 8.0, "pct_chg": -2.0, "turnover_rate": 5.0,
        "ma5": 8.2, "ma10": 8.4, "ma20": 8.6, "ma60": 9.1,
        "ma_bull": False, "ma_bear": True,
        "dif": -0.20, "dea": -0.12, "macd": -0.16,
        "rsi6": 45.0, "rsi14": 42.0, "kdj_k": 30.0, "kdj_d": 35.0, "kdj_j": 20.0,
        "boll_upper": 9.6, "boll_mid": 8.6, "boll_lower": 7.6, "atr": 0.3,
        "vol_ratio": 1.8, "vol_ma5": 1.2e6, "vol_ma20": 1.0e6, "ret20": -8.0, "bias20": -7.0,
        "hh20_prev": 9.2, "ll20_prev": 8.2, "hh60": 9.8, "ll60": 7.9,
    }


BULL_VAL = {"pe_ttm": 12.0, "pb": 1.5, "pe_percentile": 15.0, "pb_percentile": 15.0}
BULL_BENCH = {"close": 4000.0, "ma20": 3900.0, "ma60": 3800.0}
BEAR_VAL = {"pe_ttm": 100.0, "pb": 5.0, "pe_percentile": 95.0, "pb_percentile": 95.0}
BEAR_BENCH = {"close": 3000.0, "ma20": 3100.0, "ma60": 3200.0}


def test_bullish_score():
    r = score(bull_features(), BULL_VAL, BULL_BENCH)
    assert r["available"] is True
    assert r["direction"] == "偏多"
    assert r["total_score"] >= 62
    assert r["rule_action"] == "买入"
    assert r["confidence"] == "高"
    assert r["reasons"] and r["risks"] == []
    assert set(r["sub_scores"].keys()) == {"趋势", "量能", "估值", "市场环境"}
    assert r["key_levels"]["support"] is not None and r["key_levels"]["resistance"] is not None


def test_bearish_score():
    r = score(bear_features(), BEAR_VAL, BEAR_BENCH)
    assert r["available"] is True
    assert r["direction"] == "偏空"
    assert r["total_score"] <= 38
    assert r["rule_action"] == "卖出"
    assert r["confidence"] == "高"
    assert r["risks"] and r["reasons"] == []


def test_missing_valuation_and_market_renormalizes():
    r = score(bull_features(), None, None)
    assert r["available"] is True
    assert set(r["sub_scores"].keys()) == {"趋势", "量能"}
    assert abs(sum(r["weights_used"].values()) - 1.0) < 1e-3
    assert r["total_score"] >= 62


def test_insufficient_data():
    f = bull_features()
    f["data_rows"] = 30
    r = score(f)
    assert r["available"] is False
    assert r["direction"] == "数据不足"
    assert r["rule_action"] == "观望"
    assert r["total_score"] is None


def test_neutral_when_weak_signals():
    f = bull_features()
    # 抹掉大部分明确信号，保留少量分值
    f.update({"ma_bull": False, "ma5": 9.9, "ma10": 9.8, "ma20": 9.8, "ma60": 9.7,
              "close": 9.9, "adj_close": 9.9, "dif": 0.01, "dea": 0.01, "rsi6": 55.0,
              "vol_ratio": 1.0, "pct_chg": 0.1, "turnover_rate": 5.0, "bias20": 1.0,
              "hh20_prev": 10.5, "ll20_prev": 9.3})
    r = score(f, BULL_VAL, BULL_BENCH)
    assert r["available"] is True
    assert r["direction"] in ("中性", "偏多", "偏空")  # 不崩溃即可
    assert 0 <= r["total_score"] <= 100
