# -*- coding: utf-8 -*-
"""REST API 路由。"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import math
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import chat as chat_mod
from . import paper as paper_mod
from . import providers as prov
from .config import (APP_NAME, BENCHMARK_CODE, BENCHMARK_NAME, ROOT_DIR, RULE_VERSION, VERSION,
                     clear_llm_api_key, get_data_dir, get_llm_config, llm_public_config, save_llm_config)
from .db import db_conn, now_str
from .decision import generate_decision_card, get_latest_card, load_indicator_frame
from .indicators import compute_indicators, latest_features
from .jobs import run_daily
from .knowledge import get_knowledge
from .paper import PaperError
from .plugins import manager as plugin_manager
from .providers import normalize_code

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic 请求模型
# ---------------------------------------------------------------------------

class WatchlistAdd(BaseModel):
    code: str
    note: str = ""


class AnalyzeRequest(BaseModel):
    use_llm: bool = True
    refresh: bool = False


class JobRunRequest(BaseModel):
    use_llm: bool = True


class LlmSettingsIn(BaseModel):
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    clear: bool = False


class PaperAccountCreate(BaseModel):
    name: str
    initial_cash: float = Field(default=100000.0, gt=0)


class PaperOrderIn(BaseModel):
    code: str
    side: str
    qty: int
    trade_date: Optional[str] = None
    note: str = ""


class ApplySignalIn(BaseModel):
    code: str
    ratio: float = 0.2
    trade_date: Optional[str] = None


class ChatIn(BaseModel):
    message: str
    skill: str = "uzi-skill"


class PluginToggleIn(BaseModel):
    enabled: bool


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _clean(v: Any, nd: int = 4):
    if v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return v if isinstance(v, (int, str, bool, dict, list)) else None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def _safe_code(raw: str) -> str:
    try:
        return normalize_code(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _ml_meta() -> Optional[dict]:
    p = Path(get_data_dir()) / "models" / "lgbm_meta.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:
        return None


def _ml_view(code: str) -> Optional[dict]:
    with db_conn() as conn:
        r = conn.execute(
            "SELECT * FROM ml_score WHERE code=? ORDER BY trade_date DESC, created_at DESC LIMIT 1", (code,)).fetchone()
    if r is None:
        return None
    out = {k: r[k] for k in r.keys()}
    meta = _ml_meta() or {}
    tm = meta.get("test_metrics") or {}
    bt = tm.get("backtest_20d_rebalance") or {}
    rank_ic = tm.get("rank_ic_mean")
    out["model_test_rank_ic"] = _clean(rank_ic, 4)
    out["model_test_icir"] = _clean(tm.get("icir"), 4)
    out["model_test_periods"] = bt.get("periods")
    out["model_test_excess"] = _clean(bt.get("mean_period_excess"), 4)
    out["model_trust"] = "weak" if (rank_ic is None or rank_ic <= 0.01) else "ok"
    return out


def _card_view(card: Optional[dict], code: str = "") -> Optional[dict]:
    if card is None:
        return None
    out = dict(card)
    # 附加最新原始行情
    with db_conn() as conn:
        if not code:
            code = out.get("code", "")
        q = conn.execute(
            "SELECT close, pct_chg, trade_date FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1", (code,)
        ).fetchone()
        if q:
            out["close"] = _clean(q["close"], 2)
            out["pct_chg"] = _clean(q["pct_chg"], 2)
        nm = conn.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
        out["name"] = nm["name"] if nm and nm["name"] else code
    out.setdefault("weights_used", {})
    return out


# ---------------------------------------------------------------------------
# 元信息 / 设置
# ---------------------------------------------------------------------------

@router.get("/meta")
def meta():
    llm = llm_public_config()
    with db_conn() as conn:
        latest = conn.execute("SELECT MAX(trade_date) AS d FROM daily_quote").fetchone()
        wl = conn.execute("SELECT COUNT(*) AS c FROM watchlist").fetchone()
        accounts = conn.execute("SELECT COUNT(*) AS c FROM paper_account").fetchone()
    return {
        "app_name": APP_NAME, "version": VERSION, "rule_version": RULE_VERSION,
        "llm": llm, "llm_configured": llm["configured"],
        "benchmark": {"code": BENCHMARK_CODE, "name": BENCHMARK_NAME},
        "latest_trade_date": latest["d"] if latest else None,
        "watchlist_count": wl["c"] if wl else 0,
        "paper_account_count": accounts["c"] if accounts else 0,
        "now": now_str(),
    }


@router.get("/settings/llm")
def get_llm_settings():
    return llm_public_config()


@router.put("/settings/llm")
def put_llm_settings(body: LlmSettingsIn):
    if body.clear:
        clear_llm_api_key()
    else:
        save_llm_config(api_key=(body.api_key or None), base_url=(body.base_url or None), model=(body.model or None))
    return llm_public_config()


@router.post("/setup/demo")
def setup_demo():
    """空库/新机器一键载入演示数据（虚构行情，仅用于体验界面与模拟交易）。"""
    path = ROOT_DIR / "scripts" / "seed_demo.py"
    if not path.exists():
        raise HTTPException(status_code=500, detail="找不到 scripts/seed_demo.py")
    try:
        spec = importlib.util.spec_from_file_location("astock_seed_demo", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.seed(force=False, reset_paper=True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成演示数据失败：{exc}")
    with db_conn() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM watchlist").fetchone()["c"]
    return {"ok": True, "message": "演示数据已载入（5 只虚构股票 + 演示模拟账户），可点击「刷新列表」查看。", "watchlist_count": cnt}


# ---------------------------------------------------------------------------
# 自选股
# ---------------------------------------------------------------------------

@router.get("/watchlist")
def watchlist():
    _meta = _ml_meta() or {}
    _tm = _meta.get("test_metrics") or {}
    _ric = _tm.get("rank_ic_mean")
    ml_weak = (_ric is None) or (_ric <= 0.01)
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT w.code, w.note, w.created_at, b.name FROM watchlist w "
            "LEFT JOIN stock_basic b ON b.code=w.code ORDER BY w.created_at, w.code"
        ).fetchall()
        out = []
        for r in rows:
            code = r["code"]
            q = conn.execute(
                "SELECT close, pct_chg, trade_date FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1", (code,)
            ).fetchone()
            card = conn.execute(
                "SELECT * FROM decision_card WHERE code=? ORDER BY trade_date DESC, id DESC LIMIT 1", (code,)
            ).fetchone()
            item = {
                "code": code, "name": r["name"] or code, "note": r["note"] or "",
                "price": _clean(q["close"], 2) if q else None,
                "pct_chg": _clean(q["pct_chg"], 2) if q else None,
                "trade_date": q["trade_date"] if q else None,
                "total_score": None, "direction": None, "confidence": None,
                "final_action": None, "final_confidence": None, "llm_status": None, "llm_action": None,
                "main_risk": "",
            }
            if card is not None:
                from .decision import row_to_card
                c = row_to_card(card)
                item.update(total_score=c.get("total_score"), direction=c.get("direction"),
                            confidence=c.get("confidence"), final_action=c.get("final_action"),
                            final_confidence=c.get("final_confidence"), llm_status=c.get("llm_status"),
                            llm_action=c.get("llm_action"),
                            main_risk=(c.get("risks") or [""])[0] if c.get("risks") else "")
            ml = conn.execute(
                "SELECT score, rank, universe, percentile, trade_date, model_version FROM ml_score WHERE code=? "
                "ORDER BY trade_date DESC, created_at DESC LIMIT 1", (code,)).fetchone()
            if ml is not None:
                item.update(ml_score=_clean(ml["score"], 4), ml_rank=ml["rank"], ml_universe=ml["universe"],
                            ml_percentile=_clean(ml["percentile"], 1), ml_trade_date=ml["trade_date"],
                            ml_model_version=ml["model_version"], ml_weak=ml_weak,
                            ml_test_rank_ic=_clean(_ric, 4))
            out.append(item)
    return {"items": out, "count": len(out)}


@router.post("/watchlist")
def add_watchlist(body: WatchlistAdd):
    code = _safe_code(body.code)
    try:
        info = prov.ensure_basic(code)
    except Exception:
        info = {"code": code, "name": code}
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO watchlist(code, note, created_at) VALUES(?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET note=excluded.note",
            (code, (body.note or "").strip(), now_str()),
        )
    return {"code": code, "name": info.get("name") or code, "note": body.note or "",
            "message": "已加入自选；建议点击“立即更新”拉取行情并生成决策卡。"}


@router.delete("/watchlist/{code}")
def remove_watchlist(code: str):
    c = _safe_code(code)
    with db_conn() as conn:
        conn.execute("DELETE FROM watchlist WHERE code=?", (c,))
    return {"deleted": c}


# ---------------------------------------------------------------------------
# 决策卡 / 个股详情
# ---------------------------------------------------------------------------

@router.get("/decisions/latest")
def decisions_latest():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT w.code FROM watchlist w ORDER BY w.created_at, w.code"
        ).fetchall()
    items = []
    for r in rows:
        card = get_latest_card(r["code"])
        if card:
            items.append(_card_view(card, r["code"]))
    return {"items": items, "count": len(items)}


@router.get("/stocks/{code}/detail")
def stock_detail(code: str):
    c = _safe_code(code)
    with db_conn() as conn:
        info = conn.execute("SELECT * FROM stock_basic WHERE code=?", (c,)).fetchone()
        q = conn.execute(
            "SELECT * FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1", (c,)
        ).fetchone()
    if q is None:
        raise HTTPException(status_code=404, detail=f"{c} 还没有行情数据，请先加入自选并点“立即更新”，或运行 scripts/backfill.py --codes {c}")
    df = load_indicator_frame(c)
    hist_cols = ["trade_date", "open", "high", "low", "close", "volume", "amount", "pct_chg",
                 "turnover_rate", "adj_close", "ma5", "ma10", "ma20", "ma60", "dif", "dea", "macd",
                 "kdj_k", "kdj_d", "kdj_j", "rsi6", "rsi14", "boll_upper", "boll_mid", "boll_lower",
                 "atr", "vol_ratio"]
    tail = df.tail(250)
    history = []
    for _, r in tail.iterrows():
        row = {"trade_date": str(r["trade_date"])}
        for col in hist_cols[1:]:
            row[col] = _clean(r.get(col), 4)
        history.append(row)
    card = get_latest_card(c)
    val = prov.valuation_features(c)
    with db_conn() as conn:
        bq = conn.execute(
            "SELECT close, pct_chg, trade_date FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1",
            (BENCHMARK_CODE,),
        ).fetchone()
    bench = None
    if bq is not None:
        bench = {"code": BENCHMARK_CODE, "name": BENCHMARK_NAME,
                 "close": _clean(bq["close"], 2), "pct_chg": _clean(bq["pct_chg"], 2), "trade_date": bq["trade_date"]}
    return {
        "basic": {
            "code": c,
            "name": info["name"] if info and info["name"] else c,
            "exchange": info["exchange"] if info else "", "industry": info["industry"] if info else "",
            "is_st": bool(info["is_st"]) if info else False,
        },
        "quote": {
            "trade_date": q["trade_date"], "open": _clean(q["open"], 2), "high": _clean(q["high"], 2),
            "low": _clean(q["low"], 2), "close": _clean(q["close"], 2), "pre_close": _clean(q["pre_close"], 2),
            "pct_chg": _clean(q["pct_chg"], 2), "turnover_rate": _clean(q["turnover_rate"], 2),
            "volume": _clean(q["volume"], 0), "amount": _clean(q["amount"], 0),
        },
        "history": history,
        "card": _card_view(card, c) if card else None,
        "valuation": val,
        "benchmark": bench,
        "llm_configured": bool(get_llm_config().get("api_key")),
        "ml": _ml_view(c),
    }


@router.get("/stocks/{code}/knowledge")
def stock_knowledge(code: str):
    c = _safe_code(code)
    return get_knowledge(c)


@router.post("/stocks/{code}/knowledge/sync")
def stock_knowledge_sync(code: str):
    c = _safe_code(code)
    try:
        res = prov.sync_knowledge(c, announcement_days=365, force_profile=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"同步知识库失败：{exc}")
    return {"result": res, "knowledge": get_knowledge(c)}


@router.post("/stocks/{code}/analyze")
def analyze_stock(code: str, body: AnalyzeRequest):
    c = _safe_code(code)
    if body.refresh:
        try:
            latest = prov.latest_quote_date(c)
            start = (dt.date.fromisoformat(latest) - dt.timedelta(days=12)) if latest else (dt.date.today() - dt.timedelta(days=760))
            prov.sync_stock(c, start, dt.date.today())
        except Exception as exc:
            # 刷新失败但已有旧数据时继续用旧数据；一点数据都没有则报错
            if prov.latest_quote_date(c) is None:
                raise HTTPException(status_code=400, detail=f"刷新行情失败：{exc}")
        try:
            prov.sync_knowledge(c, announcement_days=60)
        except Exception:
            pass
    try:
        card = generate_decision_card(c, use_llm=body.use_llm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成决策卡失败：{exc}")
    return _card_view(card, c)


# ---------------------------------------------------------------------------
# 任务 / 日志
# ---------------------------------------------------------------------------

@router.post("/jobs/run")
def jobs_run(body: JobRunRequest):
    summary = run_daily(use_llm=body.use_llm)
    if not summary.get("ok") and summary.get("message"):
        return summary
    return summary


@router.get("/jobs/logs")
def jobs_logs(limit: int = 50):
    limit = max(1, min(200, int(limit)))
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM fetch_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [dict(r) for r in rows], "count": len(rows)}


# ---------------------------------------------------------------------------
# 模拟交易
# ---------------------------------------------------------------------------

def _paper_error(exc: Exception):
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/paper/accounts")
def paper_accounts():
    return {"items": paper_mod.list_accounts()}


@router.post("/paper/accounts")
def paper_create(body: PaperAccountCreate):
    try:
        return paper_mod.create_account(body.name, body.initial_cash)
    except PaperError as exc:
        raise _paper_error(exc)


@router.get("/paper/accounts/{account_id}")
def paper_detail(account_id: int):
    try:
        return paper_mod.get_account_detail(account_id)
    except PaperError as exc:
        raise _paper_error(exc)


@router.get("/paper/accounts/{account_id}/orders")
def paper_orders(account_id: int):
    try:
        return {"items": paper_mod.get_account_detail(account_id)["orders"]}
    except PaperError as exc:
        raise _paper_error(exc)


@router.post("/paper/accounts/{account_id}/orders")
def paper_order(account_id: int, body: PaperOrderIn):
    try:
        order = paper_mod.place_order(account_id, body.code, body.side, body.qty,
                                      trade_date=body.trade_date, note=body.note, source="manual")
    except PaperError as exc:
        raise _paper_error(exc)
    detail = paper_mod.get_account_detail(account_id)
    return {"order": order, "account": detail["account"], "message": f"已模拟 {order['side']} {order['qty']} 股，成交价 {order['price']:.2f}"}


@router.post("/paper/accounts/{account_id}/apply-signal")
def paper_apply_signal(account_id: int, body: ApplySignalIn):
    try:
        res = paper_mod.apply_signal(account_id, body.code, body.ratio, body.trade_date)
    except PaperError as exc:
        raise _paper_error(exc)
    if res.get("order"):
        res["account"] = paper_mod.get_account_detail(account_id)["account"]
    return res


@router.delete("/paper/accounts/{account_id}")
def paper_delete(account_id: int):
    with db_conn() as conn:
        acc = conn.execute("SELECT id, name FROM paper_account WHERE id=?", (account_id,)).fetchone()
        if acc is None:
            raise HTTPException(status_code=404, detail="模拟账户不存在")
        conn.execute("DELETE FROM paper_order WHERE account_id=?", (account_id,))
        conn.execute("DELETE FROM paper_account WHERE id=?", (account_id,))
    return {"deleted": account_id, "name": acc["name"]}


# ---------------------------------------------------------------------------
# 插件 / AI 导师对话 / LightGBM 模型
# ---------------------------------------------------------------------------

@router.get("/plugins")
def list_plugins():
    return {"plugins": plugin_manager.list_plugins(), "skills": plugin_manager.list_skills()}


@router.post("/plugins/{plugin_id}/toggle")
def toggle_plugin(plugin_id: str, body: PluginToggleIn):
    try:
        plugins = plugin_manager.set_enabled(plugin_id, body.enabled)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"插件不存在：{plugin_id}")
    return {"plugins": plugins, "skills": plugin_manager.list_skills()}


@router.get("/chat/{code}/history")
def chat_history(code: str, skill: str = "uzi-skill"):
    c = _safe_code(code)
    skill_obj = plugin_manager.get_skill(skill)
    if skill_obj is None:
        raise HTTPException(status_code=404, detail=f"技能不存在或已停用：{skill}")
    return {"code": c, "skill": {"id": skill_obj["id"], "name": skill_obj["name"], "icon": skill_obj.get("icon", ""),
                                  "starter_questions": skill_obj.get("starter_questions", [])},
            "messages": chat_mod.get_history(c, skill)}


@router.post("/chat/{code}")
def chat_ask(code: str, body: ChatIn):
    c = _safe_code(code)
    try:
        return chat_mod.ask(c, body.message, body.skill)
    except chat_mod.ChatError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/chat/{code}")
def chat_clear(code: str, skill: str = "uzi-skill"):
    c = _safe_code(code)
    return {"cleared": chat_mod.clear_history(c, skill), "code": c, "skill": skill}


@router.get("/ml/model")
def ml_model_info():
    meta_path = Path(get_data_dir()) / "models" / "lgbm_meta.json"
    if not meta_path.exists():
        return {"available": False, "message": "尚未训练模型，请运行 python scripts/ml_train.py"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"available": False, "message": f"模型元数据读取失败：{exc}"}
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT s.code, b.name, s.trade_date, s.model_version, s.score, s.predicted_return, s.rank, s.universe, s.percentile "
            "FROM ml_score s LEFT JOIN stock_basic b ON b.code=s.code WHERE s.model_version=? "
            "ORDER BY s.rank LIMIT 20", (meta.get("model_version"),)).fetchall()
    return {"available": True, "meta": meta, "top20": [dict(r) for r in rows]}


@router.get("/ml/scores")
def ml_scores(codes: str = ""):
    code_list = []
    if codes.strip():
        for raw in codes.split(","):
            if raw.strip():
                try:
                    code_list.append(normalize_code(raw.strip()))
                except ValueError:
                    continue
    with db_conn() as conn:
        if code_list:
            ph = ",".join("?" for _ in code_list)
            rows = conn.execute(
                f"SELECT s.*, b.name FROM ml_score s LEFT JOIN stock_basic b ON b.code=s.code WHERE s.code IN ({ph}) "
                "ORDER BY s.trade_date DESC, s.created_at DESC", code_list).fetchall()
        else:
            rows = conn.execute(
                "SELECT s.*, b.name FROM ml_score s LEFT JOIN stock_basic b ON b.code=s.code "
                "WHERE s.created_at = (SELECT MAX(created_at) FROM ml_score) ORDER BY s.rank").fetchall()
    seen = set(); out = []
    for r in rows:
        if r["code"] in seen:
            continue
        seen.add(r["code"]); out.append(dict(r))
    return {"items": out, "count": len(out)}
