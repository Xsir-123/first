# -*- coding: utf-8 -*-
import json

import pytest

from app import llm


def test_extract_json_fenced():
    obj = llm.extract_json('```json\n{"action":"买入","confidence":"高","summary":"ok","reasons":["a"],"risks":["b"]}\n```')
    assert obj["action"] == "买入"


def test_normalize_rejects_unknown_action():
    with pytest.raises(llm.LlmError):
        llm.normalize_llm_result({"action": "梭哈", "summary": "x"})


def test_analyze_with_llm_mocked(monkeypatch):
    content = json.dumps({"action": "增持", "confidence": "中", "summary": "趋势向上但估值不低",
                          "reasons": ["站上MA20"], "risks": ["RSI偏高"]}, ensure_ascii=False)
    monkeypatch.setattr(llm, "_call_chat", lambda cfg, msgs: content)
    res = llm.analyze_with_llm({"stock": {"code": "600519"}}, {"api_key": "test-key", "model": "deepseek-chat"})
    assert res["action"] == "增持" and res["confidence"] == "中" and res["model"] == "deepseek-chat"


def test_missing_key_raises():
    with pytest.raises(llm.LlmNotConfigured):
        llm.analyze_with_llm({}, {"api_key": ""})


def test_fuse_no_llm():
    r = llm.fuse("偏多", "买入", "高", None)
    assert r["final_action"] == "买入" and r["final_confidence"] == "高" and not r["conflict"]


def test_fuse_aligned_uses_llm_action():
    r = llm.fuse("偏多", "买入", "高", {"action": "增持", "confidence": "中"})
    assert r["final_action"] == "增持"
    assert r["final_confidence"] == "中"  # 取保守值：min(高, 中)
    assert not r["conflict"]


def test_fuse_conflict_becomes_watch():
    r = llm.fuse("偏多", "买入", "高", {"action": "卖出", "confidence": "高"})
    assert r["final_action"] == "观望"
    assert r["final_confidence"] == "低"
    assert r["conflict"] is True


def test_fuse_neutral_and_bullish_llm_waits():
    r = llm.fuse("中性", "观望", "中", {"action": "买入", "confidence": "中"})
    assert r["final_action"] == "观望"
    assert r["conflict"] is True


def test_fuse_neutral_and_bearish_llm_reduces():
    r = llm.fuse("中性", "观望", "中", {"action": "卖出", "confidence": "中"})
    assert r["final_action"] == "卖出"
    assert not r["conflict"]
