# -*- coding: utf-8 -*-
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.db import db_conn, init_db


def _make_series(n, drift, start=100.0):
    dates = pd.bdate_range(end="2026-12-18", periods=n).strftime("%Y-%m-%d").tolist()
    out = []
    px = start
    prev = px
    for i, d in enumerate(dates):
        px = px * (1 + drift) + np.sin(i / 9.0) * 0.15
        o = prev * 1.002
        h = max(o, px) * 1.01
        l = min(o, px) * 0.99
        out.append({"trade_date": d, "open": o, "high": h, "low": l, "close": px,
                    "pre_close": prev, "volume": 1_000_000 * (1 + (i % 4) * 0.1),
                    "amount": 1e8, "pct_chg": (px / prev - 1) * 100, "turnover_rate": 1.2,
                    "adj_factor": 1.0})
        prev = px
    return out


def _seed():
    rows = _make_series(120, 0.004, 100.0)
    bench = _make_series(120, 0.001, 3800.0)
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange,industry,is_st) VALUES('600519','贵州茅台','SH','白酒',0)")
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange,industry,is_st) VALUES('000300.SH','沪深300','INDEX','指数',0)")
        for r in rows:
            conn.execute(
                "INSERT OR REPLACE INTO daily_quote(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover_rate,adj_factor) "
                "VALUES('600519',?,?,?,?,?,?,?,?,?,?,?)",
                (r["trade_date"], r["open"], r["high"], r["low"], r["close"], r["pre_close"],
                 r["volume"], r["amount"], r["pct_chg"], r["turnover_rate"], r["adj_factor"]),
            )
        for r in bench:
            conn.execute(
                "INSERT OR REPLACE INTO daily_quote(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover_rate,adj_factor) "
                "VALUES('000300.SH',?,?,?,?,?,?,?,?,?,?,?)",
                (r["trade_date"], r["open"], r["high"], r["low"], r["close"], r["pre_close"],
                 r["volume"], r["amount"], r["pct_chg"], r["turnover_rate"], r["adj_factor"]),
            )


@pytest.fixture()
def client(tmp_db):
    _seed()
    from app.main import app
    with TestClient(app) as c:
        yield c


def test_meta_and_watchlist(client):
    r = client.get("/api/meta")
    assert r.status_code == 200
    m = r.json()
    assert m["llm_configured"] is False and m["app_name"]
    assert m["latest_trade_date"] == "2026-12-18"

    r = client.post("/api/watchlist", json={"code": "sh600519", "note": "测试"})
    assert r.status_code == 200 and r.json()["code"] == "600519"
    items = client.get("/api/watchlist").json()["items"]
    assert len(items) == 1 and items[0]["name"] == "贵州茅台" and items[0]["price"] is not None

    assert client.delete("/api/watchlist/600519").status_code == 200
    assert client.get("/api/watchlist").json()["count"] == 0


def test_analyze_and_detail(client):
    r = client.post("/api/stocks/600519/analyze", json={"use_llm": False, "refresh": False})
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["direction"] in ("偏多", "中性", "偏空")
    assert card["final_action"] in ("买入", "持有", "观望", "卖出")
    assert card["llm_status"] == "skipped"
    assert card["llm_action"] is None
    assert card["final_confidence"] in ("高", "中", "低")
    assert isinstance(card["sub_scores"], dict) and card["sub_scores"]
    assert isinstance(card["reasons"], list) and card["reasons"]
    assert card["rule_version"] == "v1.0"

    r = client.get("/api/stocks/600519/detail")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["basic"]["name"] == "贵州茅台"
    assert d["quote"]["close"] is not None
    assert len(d["history"]) == 120
    assert d["history"][-1]["ma20"] is not None
    assert d["card"] is not None and d["card"]["final_action"] == card["final_action"]
    assert d["llm_configured"] is False
    assert d["benchmark"] is not None and d["benchmark"]["code"] == "000300.SH"


def test_llm_settings_endpoint(client):
    assert client.get("/api/settings/llm").json()["configured"] is False
    r = client.put("/api/settings/llm", json={
        "api_key": "sk-test-12345678", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"})
    assert r.status_code == 200
    j = r.json()
    assert j["configured"] is True and j["model"] == "deepseek-chat"
    assert "sk-test-12345678" not in str(j)
    assert client.get("/api/meta").json()["llm_configured"] is True
    r2 = client.put("/api/settings/llm", json={"clear": True})
    assert r2.json()["configured"] is False


def test_jobs_run_route(client, monkeypatch):
    import app.api as api
    monkeypatch.setattr(api, "run_daily", lambda use_llm=True: {
        "ok": True, "counts": {"total": 1, "ok": 1}, "results": [], "llm_enabled": False, "use_llm": use_llm})
    r = client.post("/api/jobs/run", json={"use_llm": False})
    assert r.status_code == 200 and r.json()["ok"] is True
    logs = client.get("/api/jobs/logs").json()
    assert "items" in logs


def test_paper_api_flow(client):
    # 先生成决策卡
    client.post("/api/watchlist", json={"code": "600519"})
    client.post("/api/stocks/600519/analyze", json={"use_llm": False})
    with db_conn() as conn:
        conn.execute("UPDATE decision_card SET final_action='买入' WHERE code='600519'")

    r = client.post("/api/paper/accounts", json={"name": "API模拟账户", "initial_cash": 100000})
    assert r.status_code == 200, r.text
    aid = r.json()["account"]["id"]

    r = client.post(f"/api/paper/accounts/{aid}/orders", json={"code": "600519", "side": "BUY", "qty": 100})
    assert r.status_code == 200, r.text
    order = r.json()["order"]
    assert order["side"] == "BUY" and order["qty"] == 100 and order["price"] > 0

    # 当日卖出触发 T+1
    r = client.post(f"/api/paper/accounts/{aid}/orders", json={"code": "600519", "side": "SELL", "qty": 100})
    assert r.status_code == 400 and "T+1" in r.json()["detail"]

    # 按信号加仓（ratio=0.5，剩余资金足够买一手）
    r = client.post(f"/api/paper/accounts/{aid}/apply-signal", json={"code": "600519", "ratio": 0.5})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["card_action"] == "买入"
    assert j["order"] is not None and j["order"]["side"] == "BUY"

    d = client.get(f"/api/paper/accounts/{aid}").json()
    assert d["positions"] and d["positions"][0]["qty"] >= 100
    assert d["equity"] and d["equity"][-1]["equity"] > 0
    assert d["account"]["total_asset"] > 0
    assert client.get("/api/paper/accounts").json()["items"][0]["id"] == aid
    assert client.delete(f"/api/paper/accounts/{aid}").status_code == 200
