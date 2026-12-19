# -*- coding: utf-8 -*-
"""规则库：每条规则输出 (维度, 分值, 解释)。全部为确定性规则，可回测、可追溯。"""
from __future__ import annotations

from typing import Optional

DIMENSIONS = ["trend", "volume", "valuation", "market"]
DIM_LABELS = {"trend": "趋势", "volume": "量能", "valuation": "估值", "market": "市场环境"}


def _f(v) -> Optional[float]:
    try:
        if v is None:
            return None
        return float(v)
    except Exception:
        return None


def evaluate_rules(features: dict, valuation: Optional[dict] = None,
                   benchmark: Optional[dict] = None) -> dict:
    """返回 {ready, hits, dim_raw, available}。"""
    hits: list[dict] = []
    dim_raw = {d: 0.0 for d in DIMENSIONS}

    def add(rule_id: str, dim: str, points: float, reason: str):
        hits.append({"rule_id": rule_id, "dimension": dim, "points": float(points), "reason": reason})
        dim_raw[dim] = dim_raw.get(dim, 0.0) + float(points)

    f = features or {}
    rows = int(f.get("data_rows") or 0)
    px = _f(f.get("adj_close")) if _f(f.get("adj_close")) is not None else _f(f.get("close"))
    ma5, ma10, ma20, ma60 = _f(f.get("ma5")), _f(f.get("ma10")), _f(f.get("ma20")), _f(f.get("ma60"))
    dif, dea = _f(f.get("dif")), _f(f.get("dea"))
    rsi6, vol_ratio = _f(f.get("rsi6")), _f(f.get("vol_ratio"))
    pct_chg, turnover = _f(f.get("pct_chg")), _f(f.get("turnover_rate"))
    bias20, hh20p, ll20p = _f(f.get("bias20")), _f(f.get("hh20_prev")), _f(f.get("ll20_prev"))

    ready = rows >= 60 and all(v is not None for v in (px, ma5, ma10, ma20, ma60, dif, dea, rsi6, vol_ratio))
    if not ready:
        return {"ready": False, "hits": [], "dim_raw": dim_raw, "available": []}

    # ---------- 趋势 ----------
    if px > ma20 > ma60:
        add("trend_close_above_ma20_ma60", "trend", 15,
            f"收盘价 {px:.2f} 站上 MA20（{ma20:.2f}）且 MA20>MA60（{ma60:.2f}），中期趋势向上")
    elif px < ma20 < ma60:
        add("trend_close_below_ma20_ma60", "trend", -15,
            f"收盘价 {px:.2f} 跌破 MA20（{ma20:.2f}）且 MA20<MA60（{ma60:.2f}），中期趋势偏弱")

    if f.get("ma_bull") or (ma5 > ma10 > ma20):
        add("trend_ma_bull_align", "trend", 8, f"均线多头排列（MA5 {ma5:.2f} > MA10 {ma10:.2f} > MA20 {ma20:.2f}）")
    elif f.get("ma_bear") or (ma5 < ma10 < ma20):
        add("trend_ma_bear_align", "trend", -8, f"均线空头排列（MA5 {ma5:.2f} < MA10 {ma10:.2f} < MA20 {ma20:.2f}）")

    if dif > dea and dif > 0:
        add("trend_macd_bull_above_zero", "trend", 8,
            f"MACD 在零轴上方多头（DIF {dif:.3f} > DEA {dea:.3f}）")
    elif dif < dea and dif < 0:
        add("trend_macd_bear_below_zero", "trend", -8,
            f"MACD 在零轴下方空头（DIF {dif:.3f} < DEA {dea:.3f}）")
    elif dif > dea:
        add("trend_macd_golden_below_zero", "trend", 4,
            f"MACD 在零轴下方金叉（DIF {dif:.3f} > DEA {dea:.3f}），弱势反弹信号")
    elif dif < dea:
        add("trend_macd_dead_above_zero", "trend", -4,
            f"MACD 在零轴上方死叉（DIF {dif:.3f} < DEA {dea:.3f}），上行动能减弱")

    if rsi6 >= 85:
        add("trend_rsi_overbought", "trend", -8, f"RSI(6)={rsi6:.1f} ≥ 85，短期超买，追高风险大")
    elif rsi6 <= 20:
        add("trend_rsi_oversold", "trend", 4, f"RSI(6)={rsi6:.1f} ≤ 20，短期超卖（仅提示反弹可能，不单独看多）")

    if hh20p is not None and px >= hh20p * 0.999 and vol_ratio >= 1.2:
        add("trend_breakout_20d", "trend", 7, f"放量突破近 20 日高点（{hh20p:.2f}，量比 {vol_ratio:.2f}）")
    elif ll20p is not None and px <= ll20p * 1.001 and vol_ratio >= 1.2:
        add("trend_breakdown_20d", "trend", -7, f"放量跌破近 20 日低点（{ll20p:.2f}，量比 {vol_ratio:.2f}）")

    if bias20 is not None:
        if bias20 > 15:
            add("trend_bias_overextended", "trend", -5, f"收盘价高于 MA20 达 {bias20:.1f}%，短期乖离过大")
        elif bias20 < -15:
            add("trend_bias_oversold", "trend", 5, f"收盘价低于 MA20 达 {bias20:.1f}%，短期超跌")

    # ---------- 量能 ----------
    if vol_ratio >= 1.5 and pct_chg is not None and pct_chg > 0:
        add("volume_up_with_volume", "volume", 10, f"量比 {vol_ratio:.2f} ≥ 1.5 且当日收涨 {pct_chg:.2f}%，量价配合")
    elif vol_ratio >= 1.5 and pct_chg is not None and pct_chg < 0:
        add("volume_down_with_volume", "volume", -10, f"量比 {vol_ratio:.2f} ≥ 1.5 且当日下跌 {pct_chg:.2f}%，放量下跌")
    if turnover is not None and turnover >= 20:
        add("volume_turnover_hot", "volume", -5, f"换手率 {turnover:.2f}% ≥ 20%，筹码博弈激烈")

    available = ["trend", "volume"]

    # ---------- 估值（可选） ----------
    if valuation:
        pe, pb = _f(valuation.get("pe_ttm")), _f(valuation.get("pb"))
        pe_pct, pb_pct = _f(valuation.get("pe_percentile")), _f(valuation.get("pb_percentile"))
        if pe is not None:
            if pe <= 0:
                add("valuation_pe_negative", "valuation", -8, f"PE(TTM)={pe:.2f} 为负，公司处于亏损状态")
            elif pe_pct is not None:
                if pe_pct >= 80:
                    add("valuation_pe_high", "valuation", -8, f"PE(TTM)={pe:.2f} 处于近一年 {pe_pct:.0f}% 分位（高位）")
                elif pe_pct <= 20:
                    add("valuation_pe_low", "valuation", 8, f"PE(TTM)={pe:.2f} 处于近一年 {pe_pct:.0f}% 分位（低位）")
        if pb is not None and pb > 0 and pb_pct is not None:
            if pb_pct >= 80:
                add("valuation_pb_high", "valuation", -5, f"PB={pb:.2f} 处于近一年 {pb_pct:.0f}% 分位（高位）")
            elif pb_pct <= 20:
                add("valuation_pb_low", "valuation", 5, f"PB={pb:.2f} 处于近一年 {pb_pct:.0f}% 分位（低位）")
        available.append("valuation")

    # ---------- 市场环境（可选） ----------
    if benchmark:
        bpx = _f(benchmark.get("adj_close")) if _f(benchmark.get("adj_close")) is not None else _f(benchmark.get("close"))
        bma20, bma60 = _f(benchmark.get("ma20")), _f(benchmark.get("ma60"))
        if bpx is not None and bma20 is not None and bma60 is not None:
            if bpx > bma20 > bma60:
                add("market_benchmark_warm", "market", 6,
                    f"沪深300（{bpx:.2f}）站上 MA20（{bma20:.2f}）且 MA20>MA60，市场环境偏暖")
            elif bpx < bma20 < bma60:
                add("market_benchmark_cold", "market", -6,
                    f"沪深300（{bpx:.2f}）跌破 MA20（{bma20:.2f}）且 MA20<MA60，市场环境偏冷")
            elif bpx > bma20:
                add("market_benchmark_mild_warm", "market", 3, f"沪深300（{bpx:.2f}）站上 MA20，市场环境中性偏暖")
            elif bpx < bma20:
                add("market_benchmark_mild_cold", "market", -3, f"沪深300（{bpx:.2f}）跌破 MA20，市场中中性偏冷")
            available.append("market")

    return {"ready": True, "hits": hits, "dim_raw": dim_raw, "available": available}
