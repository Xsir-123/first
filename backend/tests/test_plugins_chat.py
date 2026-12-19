# -*- coding: utf-8 -*-
"""插件系统 / 对话历史 / LightGBM 模型分 API 测试（不调用真实 LLM）。"""
import pytest
from fastapi.testclient import TestClient

from app.db import db_conn, init_db


@pytest.fixture()
def client(tmp_db):
    from app.main import app
    with TestClient(app) as c:
        yield c


def test_plugins_api_and_toggle(client):
    from app.plugins import manager
    manager.load(force=True)
    r = client.get("/api/plugins")
    assert r.status_code == 200
    j = r.json()
    pids = {p["id"] for p in j["plugins"]}
    assert {"uzi-skill", "ai-hedge-fund", "daily-analysis"} <= pids
    sids = {s["id"] for s in j["skills"]}
    assert {"uzi-skill", "ai-hedge-fund", "daily-analysis"} <= sids
    uzi = next(s for s in j["skills"] if s["id"] == "uzi-skill")
    assert len(uzi["starter_questions"]) >= 3
    # 停用再启用
    r = client.post("/api/plugins/daily-analysis/toggle", json={"enabled": False})
    assert r.status_code == 200
    assert "daily-analysis" not in {s["id"] for s in r.json()["skills"]}
    r = client.post("/api/plugins/daily-analysis/toggle", json={"enabled": True})
    assert "daily-analysis" in {s["id"] for s in r.json()["skills"]}
    # 不存在的插件
    r = client.post("/api/plugins/no-such-plugin/toggle", json={"enabled": True})
    assert r.status_code == 404


def test_chat_history_and_clear(client):
    init_db()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO chat_message(code,skill_id,role,content,created_at) VALUES('600519','uzi-skill','user','测试提问','2026-12-19 10:00:00')")
        conn.execute(
            "INSERT INTO chat_message(code,skill_id,role,content,created_at) VALUES('600519','uzi-skill','assistant','测试回复','2026-12-19 10:00:05')")
    r = client.get("/api/chat/600519/history?skill=uzi-skill")
    assert r.status_code == 200
    msgs = r.json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "测试提问"
    # 不同技能不串历史
    r2 = client.get("/api/chat/600519/history?skill=ai-hedge-fund")
    assert r2.json()["messages"] == []
    # 不存在的技能
    r3 = client.get("/api/chat/600519/history?skill=not-a-skill")
    assert r3.status_code == 404
    # 清空
    r = client.delete("/api/chat/600519?skill=uzi-skill")
    assert r.json()["cleared"] == 2
    assert client.get("/api/chat/600519/history?skill=uzi-skill").json()["messages"] == []


def test_ml_scores_and_watchlist_api(client):
    init_db()
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO stock_basic(code,name,exchange,industry,is_st) VALUES('600519','贵州茅台','SH','白酒',0)")
        conn.execute("INSERT INTO watchlist(code,note,created_at) VALUES('600519','','2026-12-19 10:00:00')")
        conn.execute(
            "INSERT OR REPLACE INTO ml_score(code,trade_date,model_version,score,predicted_return,rank,universe,percentile,created_at) "
            "VALUES('600519','2026-12-18','test_model',0.012,0.012,15,150,90.0,'2026-12-19 10:00:00')")
    r = client.get("/api/ml/scores?codes=600519")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1 and items[0]["rank"] == 15 and items[0]["percentile"] == pytest.approx(90.0)
    r = client.get("/api/watchlist")
    assert r.status_code == 200
    it = r.json()["items"][0]
    assert it["ml_rank"] == 15 and it["ml_universe"] == 150
    assert it["ml_percentile"] == pytest.approx(90.0)
    assert it["ml_weak"] is True  # 没有 lgbm_meta.json 时保守标记为弱
    # 没有模型元数据时 /api/ml/model 返回 available False（临时数据目录里无模型文件）
    r = client.get("/api/ml/model")
    assert r.status_code == 200
    assert r.json()["available"] is False
