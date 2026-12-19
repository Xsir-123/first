# -*- coding: utf-8 -*-
"""股票知识库读取：公司资料 / 财务 / 公告 / 新闻 / 资金流，以及给 LLM 的精简上下文。"""
from __future__ import annotations

from typing import Optional

from .db import db_conn


def _row(r) -> dict:
    return {k: r[k] for k in r.keys()}


def get_knowledge(code: str, as_of_date: Optional[str] = None) -> dict:
    """返回某只股票的全部本地知识库内容（给 API / 前端用）。"""
    with db_conn() as conn:
        prof = conn.execute("SELECT * FROM company_profile WHERE code=?", (code,)).fetchone()
        if as_of_date:
            fin = conn.execute(
                "SELECT * FROM financial_report WHERE code=? AND report_date<=? ORDER BY report_date DESC LIMIT 12",
                (code, as_of_date)).fetchall()
            ann = conn.execute(
                "SELECT * FROM announcement WHERE code=? AND substr(publish_time,1,10)<=? ORDER BY publish_time DESC LIMIT 40",
                (code, as_of_date)).fetchall()
            news = conn.execute(
                "SELECT * FROM news_item WHERE code=? AND substr(published_at,1,10)<=? ORDER BY published_at DESC LIMIT 40",
                (code, as_of_date)).fetchall()
            mf = conn.execute(
                "SELECT * FROM money_flow WHERE code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 120",
                (code, as_of_date)).fetchall()
        else:
            fin = conn.execute("SELECT * FROM financial_report WHERE code=? ORDER BY report_date DESC LIMIT 12", (code,)).fetchall()
            ann = conn.execute("SELECT * FROM announcement WHERE code=? ORDER BY publish_time DESC LIMIT 40", (code,)).fetchall()
            news = conn.execute("SELECT * FROM news_item WHERE code=? ORDER BY published_at DESC LIMIT 40", (code,)).fetchall()
            mf = conn.execute("SELECT * FROM money_flow WHERE code=? ORDER BY trade_date DESC LIMIT 120", (code,)).fetchall()
        # 自选/名录中的名称
        nm = conn.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
        basic_name = nm["name"] if nm and nm["name"] else code

    mf_list = [_row(r) for r in mf]  # trade_date desc
    summary = {}
    if mf_list:
        def _sum_last(n):
            vals = [x["main_net"] for x in mf_list[:n] if x.get("main_net") is not None]
            return round(sum(vals), 2) if vals else None
        latest = mf_list[0]
        summary = {
            "latest_date": latest.get("trade_date"),
            "close": latest.get("close"), "pct_chg": latest.get("pct_chg"),
            "main_net_latest": latest.get("main_net"),
            "main_net_pct_latest": latest.get("main_net_pct"),
            "main_net_5d": _sum_last(5),
            "main_net_10d": _sum_last(10),
            "main_net_20d": _sum_last(20),
            "days": len(mf_list),
        }
    return {
        "code": code,
        "name": (prof["name"] if prof and prof["name"] else basic_name),
        "is_demo": bool(str(basic_name).startswith("演示")),
        "profile": _row(prof) if prof else None,
        "financials": [_row(r) for r in fin],
        "announcements": [_row(r) for r in ann],
        "news": [_row(r) for r in news],
        "money_flow": {"summary": summary, "recent": mf_list[:30]},
        "counts": {"financials": len(fin), "announcements": len(ann), "news": len(news),
                   "money_flow_days": len(mf_list), "has_profile": bool(prof)},
    }


def _yi(v, nd: int = 2) -> Optional[float]:
    try:
        return None if v is None else round(float(v) / 1e8, nd)
    except Exception:
        return None


def build_knowledge_context(code: str, as_of_date: Optional[str] = None) -> dict:
    """给 LLM 的精简知识包：公司画像 + 最近 4 期财务 + 近期资金流 + 近期公告/新闻标题。"""
    k = get_knowledge(code, as_of_date=as_of_date)
    out: dict = {"stock_name": k.get("name", code)}
    prof = k.get("profile") or {}
    if prof:
        out["company"] = {
            "industry": prof.get("industry") or "",
            "main_business": (prof.get("main_business") or "")[:200],
            "listing_date": prof.get("listing_date") or "",
        }
    fin_ctx = []
    for f in (k.get("financials") or [])[:4]:
        fin_ctx.append({
            "report_date": f.get("report_date"),
            "revenue_yi": _yi(f.get("revenue")), "revenue_yoy_pct": _round(f.get("revenue_yoy")),
            "net_profit_yi": _yi(f.get("net_profit")), "net_profit_yoy_pct": _round(f.get("net_profit_yoy")),
            "roe_pct": _round(f.get("roe")), "gross_margin_pct": _round(f.get("gross_margin")),
            "debt_ratio_pct": _round(f.get("debt_ratio")), "ocf_yi": _yi(f.get("ocf")),
            "eps": _round(f.get("eps")),
        })
    if fin_ctx:
        out["financial_reports_latest4"] = fin_ctx
    s = (k.get("money_flow") or {}).get("summary") or {}
    if s:
        out["money_flow"] = {
            "latest_date": s.get("latest_date"),
            "main_net_latest_yi": _yi(s.get("main_net_latest"), 3),
            "main_net_pct_latest": _round(s.get("main_net_pct_latest")),
            "main_net_5d_yi": _yi(s.get("main_net_5d"), 3),
            "main_net_20d_yi": _yi(s.get("main_net_20d"), 3),
        }
    ann = [{"date": a.get("publish_time", "")[:10], "title": (a.get("title") or "")[:90]}
           for a in (k.get("announcements") or [])[:8]]
    if ann:
        out["announcements_recent"] = ann
    news = [{"date": n.get("published_at", "")[:10], "source": n.get("source") or "",
             "title": (n.get("title") or "")[:90]}
            for n in (k.get("news") or [])[:8]]
    if news:
        out["news_recent"] = news
    return out


def _round(v):
    try:
        return None if v is None else round(float(v), 2)
    except Exception:
        return None
