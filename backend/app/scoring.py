# -*- coding: utf-8 -*-
"""打分与决策卡生成：规则命中 -> 维度分 -> 加权总分 -> 方向/置信度/关键位/建议。"""
from __future__ import annotations

from typing import Optional

from .config import RULE_VERSION
from .rules import DIM_LABELS, evaluate_rules

DIM_WEIGHTS = {"trend": 0.40, "volume": 0.20, "valuation": 0.25, "market": 0.15}
DIRECTION_BULL = 62.0
DIRECTION_BEAR = 38.0


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _r(v, n=2):
    try:
        return round(float(v), n)
    except Exception:
        return None


def score(features: dict, valuation: Optional[dict] = None,
          benchmark: Optional[dict] = None) -> dict:
    """返回规则决策结果（不含 LLM）。"""
    ev = evaluate_rules(features, valuation, benchmark)
    if not ev["ready"]:
        return {
            "available": False, "data_rows": int(features.get("data_rows") or 0),
            "total_score": None, "direction": "数据不足", "confidence": "低",
            "sub_scores": {}, "weights_used": {}, "rule_action": "观望",
            "reasons": [], "risks": [], "key_levels": {},
            "action_hint": "数据不足（至少需要 60 个交易日的日线数据），暂不给出方向判断。",
            "invalidate_if": "待数据补足（≥60 个交易日）后重新评估。",
            "hits": [], "dimension_raw": ev["dim_raw"], "rule_version": RULE_VERSION,
        }

    hits = ev["hits"]
    available = ev["available"]
    dim_scores = {}
    for d in available:
        raw = ev["dim_raw"].get(d, 0.0)
        dim_scores[d] = round(_clamp(50.0 + raw, 0.0, 100.0), 1)

    base_sum = sum(DIM_WEIGHTS[d] for d in available)
    weights = {d: round(DIM_WEIGHTS[d] / base_sum, 4) for d in available}
    total = round(sum(dim_scores[d] * weights[d] for d in available), 1)

    if total >= DIRECTION_BULL:
        direction = "偏多"
    elif total <= DIRECTION_BEAR:
        direction = "偏空"
    else:
        direction = "中性"

    # 置信度：方向一致性 + 数据完整度
    if direction == "偏多":
        agreeing = sum(1 for d in available if dim_scores[d] >= 55.0)
        conflicting = sum(1 for d in available if dim_scores[d] <= 45.0)
    elif direction == "偏空":
        agreeing = sum(1 for d in available if dim_scores[d] <= 45.0)
        conflicting = sum(1 for d in available if dim_scores[d] >= 55.0)
    else:
        agreeing = sum(1 for d in available if 45.0 < dim_scores[d] < 55.0)
        conflicting = sum(1 for d in available if dim_scores[d] >= 60.0 or dim_scores[d] <= 40.0)
    completeness = len(available) / 4.0
    if agreeing >= 3 and conflicting == 0 and completeness >= 0.75:
        confidence = "高"
    elif agreeing >= 2:
        confidence = "中"
    else:
        confidence = "低"

    # 理由/风险：按分值与分值绝对值排序
    pos = sorted([h for h in hits if h["points"] > 0], key=lambda h: -h["points"])[:3]
    neg = sorted([h for h in hits if h["points"] < 0], key=lambda h: h["points"])[:3]
    reasons = [h["reason"] for h in pos]
    risks = [h["reason"] for h in neg]

    # 关键价位（前复权口径）
    px = _f(features.get("adj_close")) or _f(features.get("close"))
    ma20, ma60 = _f(features.get("ma20")), _f(features.get("ma60"))
    hh20p, ll20p = _f(features.get("hh20_prev")), _f(features.get("ll20_prev"))
    hh60, ll60 = _f(features.get("hh60")), _f(features.get("ll60"))
    supports = [x for x in (ma20, ma60, ll20p, ll60) if x is not None and px is not None and x < px]
    resistances = [x for x in (hh20p, hh60, ma20, ma60) if x is not None and px is not None and x > px]
    support = max(supports) if supports else (min([x for x in (ll20p, ll60) if x is not None], default=None))
    resistance = min(resistances) if resistances else (max([x for x in (hh20p, hh60) if x is not None], default=None))
    key_levels = {
        "support": _r(support), "resistance": _r(resistance),
        "ma20": _r(ma20), "ma60": _r(ma60), "high20": _r(hh20p), "low20": _r(ll20p),
        "high60": _r(hh60), "low60": _r(ll60), "current": _r(px),
        "basis": "前复权价",
    }

    if direction == "偏多":
        rule_action = "买入"
        hint = (f"规则面偏多：趋势与量能信号占优。可纳入关注/分批计划，不追高；"
                f"回踩 MA20（{ma20:.2f}）附近缩量企稳更佳，跌破 MA60（{ma60:.2f}）需重新评估。")
        invalidate = f"若收盘跌破 MA60（{ma60:.2f}）或放量跌破近 20 日低点（{ll20p:.2f} 附近），本判断需重新评估。"
    elif direction == "偏空":
        rule_action = "卖出"
        hint = (f"规则面偏空：趋势与量能偏弱。建议回避/减仓，等重新站上 MA20（{ma20:.2f}）"
                f"并伴随量能改善后再观察。")
        invalidate = f"若收盘重新站上 MA20（{ma20:.2f}）且成交明显放大，本判断需重新评估。"
    else:
        rule_action = "观望"
        hint = (f"规则面中性：多空信号交织。建议观望等待方向确认；"
                f"靠近 MA20（{ma20:.2f}）/ MA60（{ma60:.2f}）区间时留意量能变化。")
        invalidate = f"若放量突破近 20 日高点（{hh20p:.2f} 附近）或跌破近 20 日低点（{ll20p:.2f} 附近），需重新评估。"

    sub_scores_label = {DIM_LABELS[d]: dim_scores[d] for d in available}
    weights_label = {DIM_LABELS[d]: weights[d] for d in available}
    return {
        "available": True, "data_rows": int(features.get("data_rows") or 0),
        "total_score": total, "direction": direction, "confidence": confidence,
        "sub_scores": sub_scores_label, "weights_used": weights_label,
        "rule_action": rule_action, "reasons": reasons, "risks": risks,
        "key_levels": key_levels, "action_hint": hint, "invalidate_if": invalidate,
        "hits": hits, "dimension_raw": ev["dim_raw"], "rule_version": RULE_VERSION,
    }


def _f(v):
    try:
        return None if v is None else float(v)
    except Exception:
        return None
