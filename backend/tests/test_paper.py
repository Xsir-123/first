# -*- coding: utf-8 -*-
import pytest

from app.db import db_conn, init_db
from app import paper
from app.paper import PaperError


DATES = ["2026-12-15", "2026-12-16", "2026-12-17"]
CLOSES = {"600519": [100.0, 102.0, 105.0], "000300.SH": [4000.0, 4010.0, 4030.0]}


def seed_market():
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange) VALUES('600519','贵州茅台','SH')")
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange) VALUES('000300.SH','沪深300','INDEX')")
        for code, closes in CLOSES.items():
            for d, c in zip(DATES, closes):
                conn.execute(
                    "INSERT OR REPLACE INTO daily_quote(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover_rate,adj_factor) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,1)", (code, d, c, c * 1.01, c * 0.99, c, c, 1e6, 1e8, 0.5, 1.0)
                )


def test_buy_sell_t_plus_1_and_fees(tmp_db):
    seed_market()
    acc = paper.create_account("测试账户", 100000.0)
    aid = acc["account"]["id"]
    assert acc["account"]["cash"] == 100000.0

    o = paper.place_order(aid, "600519", "BUY", 100, trade_date="2026-12-15")
    # 费用 = 佣金 max(5, 10000*0.00025=2.5)=5 + 过户费 10000*0.00001=0.1 = 5.1
    assert o["price"] == 100.0 and o["fee"] == 5.1 and o["amount"] == 10000.0
    d = paper.get_account_detail(aid)
    assert d["account"]["cash"] == pytest.approx(100000 - 10000 - 5.1, abs=0.01)
    pos = d["positions"][0]
    assert pos["qty"] == 100 and pos["sellable"] == 0 and pos["avg_cost"] == pytest.approx(100.0)

    # T+1：当日不可卖
    with pytest.raises(PaperError) as ei:
        paper.place_order(aid, "600519", "SELL", 100, trade_date="2026-12-15")
    assert "T+1" in str(ei.value)

    # 次日可卖
    o2 = paper.place_order(aid, "600519", "SELL", 100, trade_date="2026-12-16")
    # 卖出费用 = 5 + 10200*0.00001=0.102 + 10200*0.0005=5.1 -> 10.202 -> 10.2
    assert o2["price"] == 102.0 and o2["fee"] == 10.2
    d = paper.get_account_detail(aid)
    assert d["positions"] == []
    assert d["account"]["cash"] == pytest.approx(100000 - 10000 - 5.1 + 10200 - 10.2, abs=0.02)
    assert d["metrics"]["realized_pnl"] == pytest.approx((102 - 100) * 100 - 10.2, abs=0.02)
    assert len(d["equity"]) == 3
    assert d["equity"][0]["date"] == "2026-12-15" and d["equity"][-1]["date"] == "2026-12-17"
    assert d["equity"][-1]["equity"] > 100000


def test_lot_and_cash_validation(tmp_db):
    seed_market()
    aid = paper.create_account("测试2", 100000.0)["account"]["id"]
    with pytest.raises(PaperError):
        paper.place_order(aid, "600519", "BUY", 150)
    with pytest.raises(PaperError):
        paper.place_order(aid, "600519", "BUY", 2000)  # 20万，资金不足
    with pytest.raises(PaperError):
        paper.place_order(aid, "600519", "BUY", 100, trade_date="2026-12-13")  # 无行情
    with pytest.raises(PaperError):
        paper.create_account("测试2", 50000)  # 重名


def test_apply_signal_buy_and_watch(tmp_db):
    seed_market()
    aid = paper.create_account("信号账户", 100000.0)["account"]["id"]
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO decision_card(code,trade_date,direction,final_action,final_confidence,rule_version) "
            "VALUES('600519','2026-12-16','偏多','买入','高','v1.0')"
        )
    res = paper.apply_signal(aid, "600519", ratio=0.5, trade_date="2026-12-16")
    assert res["order"] is not None and res["order"]["side"] == "BUY"
    # 预算 50000 / (102*100) = 4.9 -> 400 股
    assert res["order"]["qty"] == 400
    # 修改建议为观望，不产生交易
    with db_conn() as conn:
        conn.execute("UPDATE decision_card SET final_action='观望' WHERE code='600519'")
    res2 = paper.apply_signal(aid, "600519", ratio=0.5, trade_date="2026-12-17")
    assert res2["order"] is None and "观望" in res2["message"]
