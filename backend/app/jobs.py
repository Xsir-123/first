# -*- coding: utf-8 -*-
"""每日任务：补数据 -> 校验/更新 -> 估值/指数 -> 重新生成决策卡（可选 LLM）。"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Optional

from .config import BENCHMARK_CODE, get_llm_config
from .db import db_conn, log_fetch, now_str
from .decision import generate_decision_card
from .providers import (ensure_basic, latest_quote_date, normalize_code, sync_calendar,
                        sync_index, sync_knowledge, sync_stock, sync_valuation)

logger = logging.getLogger(__name__)


def _list_codes(codes: Optional[list[str]] = None) -> list[str]:
    if codes:
        out = []
        for c in codes:
            nc = normalize_code(c)
            if nc not in out:
                out.append(nc)
        with db_conn() as conn:
            for c in out:
                conn.execute("INSERT OR IGNORE INTO watchlist(code,note,created_at) VALUES(?,?,?)",
                             (c, "", now_str()))
        return out
    with db_conn() as conn:
        return [r["code"] for r in conn.execute("SELECT code FROM watchlist ORDER BY code").fetchall()]


def _valuation_stale(code: str, max_days: int = 7) -> bool:
    with db_conn() as conn:
        r = conn.execute("SELECT MAX(trade_date) AS d FROM valuation_daily WHERE code=?", (code,)).fetchone()
    if not r or not r["d"]:
        return True
    try:
        last = dt.date.fromisoformat(r["d"])
        return (dt.date.today() - last).days > max_days
    except Exception:
        return True


def run_daily(use_llm: bool = True, codes: Optional[list[str]] = None) -> dict:
    started = now_str()
    target_codes = _list_codes(codes)
    if not target_codes:
        return {"ok": False, "message": "自选列表为空，请先添加自选股", "results": [], "counts": {"total": 0, "ok": 0}}
    today = dt.date.today()

    # 1) 交易日历 / 指数（失败不阻塞个股）
    try:
        sync_calendar(today - dt.timedelta(days=14), today + dt.timedelta(days=60))
    except Exception as exc:
        logger.warning("同步日历失败: %s", exc)
    try:
        last_idx = latest_quote_date(BENCHMARK_CODE)
        idx_start = dt.date.fromisoformat(last_idx) - dt.timedelta(days=12) if last_idx else today - dt.timedelta(days=760)
        sync_index(idx_start, today)
    except Exception as exc:
        logger.warning("同步沪深300指数失败: %s", exc)

    results: list[dict] = []
    for code in target_codes:
        item = {"code": code, "ok": False, "trade_date": None, "direction": None,
                "total_score": None, "final_action": None, "llm_status": None, "warnings": [], "error": ""}
        try:
            ensure_basic(code)
        except Exception:
            pass
        # 2) 增量同步日线
        try:
            latest = latest_quote_date(code)
            start = (dt.date.fromisoformat(latest) - dt.timedelta(days=12)) if latest else (today - dt.timedelta(days=760))
            sync_stock(code, start, today)
        except Exception as exc:
            item["warnings"].append(f"行情同步失败：{exc}")
        # 3) 估值（stale 才拉，最近一年）
        try:
            if _valuation_stale(code):
                sync_valuation(code, today - dt.timedelta(days=380), today)
        except Exception as exc:
            item["warnings"].append(f"估值同步失败：{exc}")
        # 3.5) 股票知识库：公司资料/财务/公告/新闻/资金流（演示股自动跳过；子项失败不影响出卡）
        try:
            kr = sync_knowledge(code, announcement_days=60)
            if kr.get("errors"):
                item["warnings"].append("部分知识库同步失败：" + "; ".join(kr["errors"])[:200])
        except Exception as exc:
            item["warnings"].append(f"知识库同步失败：{exc}")
        # 4) 决策卡
        try:
            card = generate_decision_card(code, use_llm=use_llm)
            item.update(ok=True, trade_date=card.get("trade_date"), direction=card.get("direction"),
                        total_score=card.get("total_score"), final_action=card.get("final_action"),
                        llm_status=card.get("llm_status"))
        except Exception as exc:
            item["error"] = str(exc)[:300]
        results.append(item)

    ok_count = sum(1 for x in results if x["ok"])
    summary = {
        "ok": ok_count == len(results) and len(results) > 0,
        "generated_at": now_str(), "counts": {"total": len(results), "ok": ok_count},
        "llm_enabled": bool(get_llm_config().get("api_key")), "use_llm": bool(use_llm),
        "results": results,
    }
    log_fetch("run_daily", "", today.isoformat(), "ok" if ok_count else "error", ok_count,
              f"total={len(results)} llm={use_llm}", started)
    return summary
