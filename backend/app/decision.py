# -*- coding: utf-8 -*-
"""决策卡编排：读数据 -> 算指标 -> 规则打分 -> LLM 综合分析 -> 融合 -> 存库。"""
from __future__ import annotations

import json
import logging
import math
from typing import Optional

import pandas as pd

from . import llm as llm_mod
from .config import BENCHMARK_CODE, BENCHMARK_NAME, RULE_VERSION, get_llm_config
from .db import db_conn, now_str
from .indicators import INDICATOR_COLS, compute_indicators, latest_features
from .knowledge import build_knowledge_context
from .providers import normalize_code, valuation_features
from .scoring import score

logger = logging.getLogger(__name__)

JSON_CARD_FIELDS = ["sub_scores", "reasons", "risks", "key_levels", "llm_reasons", "llm_risks"]


def _q(code: str, end_date: Optional[str] = None) -> pd.DataFrame:
    with db_conn() as conn:
        if end_date:
            rows = conn.execute(
                "SELECT * FROM daily_quote WHERE code=? AND trade_date<=? ORDER BY trade_date", (code, end_date)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM daily_quote WHERE code=? ORDER BY trade_date", (code,)).fetchall()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([dict(r) for r in rows])


def load_indicator_frame(code: str, end_date: Optional[str] = None) -> pd.DataFrame:
    q = _q(code, end_date)
    if q.empty:
        return pd.DataFrame()
    return compute_indicators(q)


def benchmark_features(end_date: Optional[str] = None) -> Optional[dict]:
    bdf = load_indicator_frame(BENCHMARK_CODE, end_date)
    if bdf.empty or len(bdf) < 60:
        return None
    f = latest_features(bdf)
    if f.get("ma20") is None or f.get("ma60") is None:
        return None
    return f


def _stock_name(code: str) -> str:
    with db_conn() as conn:
        r = conn.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
    return r["name"] if r and r["name"] else code


def _safe(v, nd=4):
    if v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def _build_llm_context(code: str, name: str, trade_date: str, feats: dict, rule: dict,
                       valuation: Optional[dict], bench: Optional[dict]) -> dict:
    tech_keys = ["ma5", "ma10", "ma20", "ma60", "dif", "dea", "macd", "kdj_k", "kdj_d", "kdj_j",
                 "rsi6", "rsi14", "boll_upper", "boll_mid", "boll_lower", "atr", "vol_ratio",
                 "ret20", "bias20", "hh20_prev", "ll20_prev", "hh60", "ll60"]
    context = {
        "stock": {"code": code, "name": name, "trade_date": trade_date,
                  "close_raw": _safe(feats.get("close"), 2), "pct_chg": _safe(feats.get("pct_chg"), 2),
                  "turnover_rate": _safe(feats.get("turnover_rate"), 2)},
        "technical": {k: _safe(feats.get(k), 3) for k in tech_keys},
        "rule_analysis": {
            "total_score": rule.get("total_score"), "direction": rule.get("direction"),
            "confidence": rule.get("confidence"), "sub_scores": rule.get("sub_scores"),
            "rule_action": rule.get("rule_action"), "reasons": rule.get("reasons"),
            "risks": rule.get("risks"), "key_levels": rule.get("key_levels"),
            "action_hint": rule.get("action_hint"), "invalidate_if": rule.get("invalidate_if"),
        },
        "valuation": valuation or "无数据",
        "market": None,
    }
    if bench:
        context["market"] = {
            "index": BENCHMARK_NAME, "close": _safe(bench.get("adj_close") if bench.get("adj_close") is not None else bench.get("close"), 2),
            "pct_chg": _safe(bench.get("pct_chg"), 2),
            "ma20": _safe(bench.get("ma20"), 2), "ma60": _safe(bench.get("ma60"), 2),
        }
    try:
        kctx = build_knowledge_context(code, trade_date)
        # 只含 stock_name 说明知识库为空，不传给 LLM
        if len(kctx) > 1:
            context["knowledge"] = kctx
    except Exception as exc:
        logger.warning("读取知识库上下文失败 %s: %s", code, exc)
    return context


def _upsert_card(card: dict) -> int:
    cols = ["code", "trade_date", "total_score", "direction", "confidence", "sub_scores", "reasons", "risks",
            "key_levels", "action_hint", "invalidate_if", "data_as_of", "rule_version",
            "llm_status", "llm_action", "llm_confidence", "llm_summary", "llm_reasons", "llm_risks",
            "llm_model", "llm_error", "final_action", "final_confidence", "fusion_note", "created_at"]
    vals = []
    for c in cols:
        v = card.get(c)
        if c in ("sub_scores", "reasons", "risks", "key_levels", "llm_reasons", "llm_risks"):
            v = json.dumps(v if v is not None else ({} if c in ("sub_scores", "key_levels") else []), ensure_ascii=False)
        vals.append(v)
    sql = f"INSERT INTO decision_card({','.join(cols)}) VALUES({','.join(['?'] * len(cols))}) " \
          "ON CONFLICT(code,trade_date) DO UPDATE SET " + \
          ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("code", "trade_date"))
    with db_conn() as conn:
        conn.execute(sql, vals)
        r = conn.execute("SELECT id FROM decision_card WHERE code=? AND trade_date=?", (card["code"], card["trade_date"])).fetchone()
    return int(r["id"])


def row_to_card(row) -> dict:
    d = dict(row)
    for k in JSON_CARD_FIELDS:
        v = d.get(k)
        if isinstance(v, str):
            try:
                d[k] = json.loads(v)
            except Exception:
                d[k] = {} if k in ("sub_scores", "key_levels") else []
        elif v is None:
            d[k] = {} if k in ("sub_scores", "key_levels") else []
    return d


def get_latest_card(code: str) -> Optional[dict]:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM decision_card WHERE code=? ORDER BY trade_date DESC, id DESC LIMIT 1", (code,)
        ).fetchone()
    return row_to_card(row) if row else None


def get_card(code: str, trade_date: str) -> Optional[dict]:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM decision_card WHERE code=? AND trade_date=?", (code, trade_date)).fetchone()
    return row_to_card(row) if row else None


def generate_decision_card(code: str, trade_date: Optional[str] = None, use_llm: bool = True,
                           llm_analyzer=None) -> dict:
    """生成（或重新生成）某只股票某个交易日的决策卡。"""
    code = normalize_code(code)
    quotes = _q(code, trade_date)
    if quotes.empty:
        raise ValueError(f"{code} 还没有行情数据，请先回补历史（scripts/backfill.py --codes {code}）")
    actual_date = str(quotes.iloc[-1]["trade_date"])
    if trade_date and actual_date != trade_date:
        # 若指定日期无行情，使用该日期之前最近的一个交易日
        trade_date = actual_date
    df = compute_indicators(quotes)
    feats = latest_features(df)
    name = _stock_name(code)
    val = valuation_features(code, actual_date)
    bench = benchmark_features(actual_date)
    rule = score(feats, val, bench)

    # 回填 historical fields
    card = {
        "code": code, "trade_date": actual_date, "total_score": rule.get("total_score"),
        "direction": rule.get("direction"), "confidence": rule.get("confidence"),
        "sub_scores": rule.get("sub_scores") or {}, "reasons": rule.get("reasons") or [],
        "risks": rule.get("risks") or [], "key_levels": rule.get("key_levels") or {},
        "action_hint": rule.get("action_hint"), "invalidate_if": rule.get("invalidate_if"),
        "data_as_of": f"{actual_date} 收盘", "rule_version": RULE_VERSION,
        "llm_status": "skipped", "llm_action": None, "llm_confidence": None, "llm_summary": None,
        "llm_reasons": [], "llm_risks": [], "llm_model": None, "llm_error": None,
        "final_action": None, "final_confidence": None, "fusion_note": None,
        "created_at": now_str(),
    }

    llm_result = None
    if not use_llm:
        card["llm_status"] = "skipped"
    elif not rule.get("available"):
        card["llm_status"] = "skipped_insufficient_data"
        card["llm_error"] = "规则数据不足（<60个交易日）"
    else:
        cfg = get_llm_config()
        if not cfg.get("api_key"):
            card["llm_status"] = "not_configured"
        else:
            context = _build_llm_context(code, name, actual_date, feats, rule, val, bench)
            try:
                analyzer = llm_analyzer or llm_mod.analyze_with_llm
                llm_result = analyzer(context, cfg)
                card.update({
                    "llm_status": "ok", "llm_action": llm_result.get("action"),
                    "llm_confidence": llm_result.get("confidence"),
                    "llm_summary": llm_result.get("summary"),
                    "llm_reasons": llm_result.get("reasons") or [],
                    "llm_risks": llm_result.get("risks") or [],
                    "llm_model": llm_result.get("model") or cfg.get("model"),
                })
            except llm_mod.LlmNotConfigured as exc:
                card["llm_status"] = "not_configured"
                card["llm_error"] = str(exc)
            except Exception as exc:
                card["llm_status"] = "error"
                card["llm_error"] = str(exc)[:500]
                logger.warning("LLM 分析失败 %s: %s", code, exc)

    fusion = llm_mod.fuse(rule.get("direction"), rule.get("rule_action"), rule.get("confidence"), llm_result)
    card.update({
        "final_action": fusion["final_action"], "final_confidence": fusion["final_confidence"],
        "fusion_note": fusion["fusion_note"],
    })
    card_id = _upsert_card(card)
    saved = get_card(code, actual_date)
    if saved is not None:
        saved["id"] = card_id
        saved["weights_used"] = rule.get("weights_used") or {}
        saved["close"] = _safe(feats.get("close"), 2)
        saved["pct_chg"] = _safe(feats.get("pct_chg"), 2)
        saved["name"] = name
        return saved
    card["id"] = card_id
    return card
