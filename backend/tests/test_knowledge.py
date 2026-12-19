# -*- coding: utf-8 -*-
"""知识库读取、时点过滤、LLM 上下文与 API 测试。"""
import pytest
from fastapi.testclient import TestClient

from app.db import db_conn, init_db
from app.knowledge import build_knowledge_context, get_knowledge


def _seed_knowledge():
    init_db()
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange,industry,is_st) VALUES('600519','贵州茅台','SH','白酒',0)")
        conn.execute(
            "INSERT OR REPLACE INTO company_profile(code,name,full_name,industry,main_business,business_scope,intro,website,region,listing_date,updated_at) "
            "VALUES('600519','贵州茅台','贵州茅台酒股份有限公司','酒、饮料和精制茶制造业','茅台酒及系列酒的生产与销售','酒类生产销售','测试简介','www.moutaichina.com','贵州仁怀','2001-08-27','2026-12-19 10:00:00')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO financial_report(code,report_date,revenue,revenue_yoy,net_profit,net_profit_yoy,roe,gross_margin,debt_ratio,ocf,eps,updated_at) "
            "VALUES('600519','2026-09-30',133283652508.95,1.82,64467425981.95,-0.25,24.47,89.58,11.90,84058979832.29,51.53,'2026-12-19 10:00:00')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO financial_report(code,report_date,revenue,revenue_yoy,net_profit,net_profit_yoy,roe,gross_margin,debt_ratio,ocf,eps,updated_at) "
            "VALUES('600519','2026-12-31',999999999999,99,999999999999,99,99,99,99,999,99,'2026-12-19 10:00:00')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO announcement(code,publish_time,title,url,source,fetched_at) VALUES('600519','2026-12-12','贵州茅台2026年中期权益分派实施公告','http://example.com/a1','cninfo','2026-12-19 10:00:00')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO announcement(code,publish_time,title,url,source,fetched_at) VALUES('600519','2027-01-05','未来公告不应进入上下文','http://example.com/a2','cninfo','2026-12-19 10:00:00')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO news_item(code,published_at,title,source,url,summary,fetched_at) VALUES('600519','2026-12-18 12:44:00','贵州茅台320亿中期分红发放落地','每日经济新闻','http://example.com/n1','摘要','2026-12-19 10:00:00')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO news_item(code,published_at,title,source,url,summary,fetched_at) VALUES('600519','2027-02-01 09:00:00','未来新闻不应进入上下文','测试','http://example.com/n2','摘要','2026-12-19 10:00:00')"
        )
        rows = [
            ("2026-12-16", 13.0, -1.0, 100000.0, 2.0, 50000.0, 30000.0, 20000.0, 50000.0),
            ("2026-12-17", 13.1, 0.5, 200000.0, 3.0, 80000.0, 70000.0, 50000.0, 100000.0),
            ("2026-12-18", 13.2, 0.8, 300000.0, 4.0, 150000.0, 100000.0, 50000.0, 150000.0),
        ]
        for d, close, pct, main, mainp, supers, larges, med, small in rows:
            conn.execute(
                "INSERT OR REPLACE INTO money_flow(code,trade_date,close,pct_chg,main_net,main_net_pct,super_large_net,super_large_pct,large_net,large_pct,medium_net,medium_pct,small_net,small_pct) "
                "VALUES('600519',?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (d, close, pct, main, mainp, supers, 1.0, larges, 1.0, med, 1.0, small, 1.0),
            )


def test_get_knowledge_aggregates_and_summary(tmp_db):
    _seed_knowledge()
    k = get_knowledge("600519")
    assert k["name"] == "贵州茅台"
    assert k["is_demo"] is False
    assert k["profile"]["industry"] == "酒、饮料和精制茶制造业"
    assert k["counts"]["financials"] == 2
    assert k["counts"]["announcements"] == 2
    assert k["counts"]["news"] == 2
    assert k["counts"]["money_flow_days"] == 3
    s = k["money_flow"]["summary"]
    assert s["latest_date"] == "2026-12-18"
    assert s["main_net_5d"] == pytest.approx(600000.0)
    assert s["main_net_20d"] == pytest.approx(600000.0)


def test_build_knowledge_context_filters_future_and_limits(tmp_db):
    _seed_knowledge()
    ctx = build_knowledge_context("600519", "2026-12-18")
    assert ctx["stock_name"] == "贵州茅台"
    assert ctx["company"]["industry"] == "酒、饮料和精制茶制造业"
    fins = ctx["financial_reports_latest4"]
    assert len(fins) == 1 and fins[0]["report_date"] == "2026-09-30"
    assert fins[0]["revenue_yi"] == pytest.approx(1332.84, abs=0.02)
    assert fins[0]["net_profit_yi"] == pytest.approx(644.67, abs=0.02)
    assert ctx["money_flow"]["latest_date"] == "2026-12-18"
    assert ctx["money_flow"]["main_net_5d_yi"] == pytest.approx(0.006, abs=0.0002)
    assert [a["date"] for a in ctx["announcements_recent"]] == ["2026-12-12"]
    assert [n["date"] for n in ctx["news_recent"]] == ["2026-12-18"]
    # 未来日期不应泄漏进上下文
    txt = str(ctx)
    assert "未来公告" not in txt and "未来新闻" not in txt and "2027-" not in txt


@pytest.fixture()
def client(tmp_db):
    from app.main import app
    with TestClient(app) as c:
        yield c


def test_knowledge_api(client):
    _seed_knowledge()
    r = client.get("/api/stocks/600519/knowledge")
    assert r.status_code == 200
    j = r.json()
    assert j["counts"]["financials"] == 2
    assert j["profile"]["name"] == "贵州茅台"
    assert len(j["news"]) == 2
    assert j["money_flow"]["summary"]["main_net_10d"] == pytest.approx(600000.0)
    # 演示股标记
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange,industry,is_st) VALUES('600001','演示·趋势龙头','SH','演示板块',0)")
    r2 = client.get("/api/stocks/600001/knowledge")
    assert r2.status_code == 200
    assert r2.json()["is_demo"] is True
