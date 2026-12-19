# -*- coding: utf-8 -*-
"""AI 导师对话：插件技能 + 本地股票数据快照 + DeepSeek 多轮对话，历史存 SQLite。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .config import get_data_dir, get_llm_config
from .db import db_conn, now_str
from .decision import get_latest_card
from .knowledge import build_knowledge_context
from .llm import LlmError, _call_chat
from .plugins import manager
from .providers import normalize_code


class ChatError(RuntimeError):
    pass


BASE_SYSTEM = (
    "你是一位面向 A 股小白的投资导师：说话直接、用大白话、不绕弯，先给结论再解释为什么。\n"
    "- 你只能依据【本地数据快照】里的数据和对话历史作答；引用任何数字/事件必须能在快照里找到，不得编造、不得凭记忆补充快照没有的数字。\n"
    "- 快照缺失的维度（例如没有财务/资金流/新闻/模型分）就坦白说“本地库暂无”，并相应降低置信度。\n"
    "- 你的判断只用于学习与研究，不承诺收益、不预测确定点位。结尾固定一句：“以上是基于数据的分析参考，不构成投资建议。”\n"
    "- 用户是新手，遇到术语用一句话解释；不要输出 JSON。\n"
)


def _ml_info(code: str) -> Optional[dict]:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT code,trade_date,model_version,score,predicted_return,rank,universe,percentile,created_at "
            "FROM ml_score WHERE code=? ORDER BY trade_date DESC, created_at DESC LIMIT 1", (code,)).fetchone()
    if row is None:
        return None
    out = {k: row[k] for k in row.keys()}
    try:
        meta_path = Path(get_data_dir()) / "models" / "lgbm_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        tm = meta.get("test_metrics") or {}
        bt = tm.get("backtest_20d_rebalance") or {}
        out["model_eval"] = {
            "test_rank_ic_mean": tm.get("rank_ic_mean"),
            "test_icir": tm.get("icir"),
            "test_rank_ic_positive_ratio": tm.get("rank_ic_positive_ratio"),
            "top20pct_excess_mean_20d": tm.get("top20pct_excess_vs_universe_mean_20d"),
            "backtest_periods": bt.get("periods"),
            "backtest_mean_period_excess": bt.get("mean_period_excess"),
            "test_range": (meta.get("data") or {}).get("test"),
            "note": "LightGBM 仅作统计参考；RankIC 低或回测期数少时预测力弱，不要当买卖依据。",
        }
    except Exception:
        pass
    return out


def build_stock_context(code: str) -> dict:
    c = normalize_code(code)
    with db_conn() as conn:
        b = conn.execute("SELECT name,industry FROM stock_basic WHERE code=?", (c,)).fetchone()
        q = conn.execute(
            "SELECT trade_date,close,pct_chg,turnover_rate,amount FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1",
            (c,)).fetchone()
    card = get_latest_card(c)
    ctx: dict = {"code": c, "name": (b["name"] if b else c), "industry": (b["industry"] if b else "")}
    if q is not None:
        ctx["latest_quote"] = {k: q[k] for k in q.keys()}
    if card:
        fields = ["data_as_of", "rule_version", "direction", "total_score", "confidence", "rule_action",
                  "sub_scores", "llm_status", "llm_action", "llm_confidence", "llm_model", "llm_summary",
                  "llm_reasons", "llm_risks", "fusion_note", "final_action", "final_confidence",
                  "key_levels", "action_hint", "invalidate_if", "created_at"]
        ctx["decision_card"] = {k: card.get(k) for k in fields if k in card}
    as_of = card.get("data_as_of") if card else None
    try:
        kctx = build_knowledge_context(c, as_of)
        if len(kctx) > 1:
            ctx["knowledge"] = kctx
    except Exception as exc:
        ctx["knowledge_error"] = str(exc)[:120]
    ml = _ml_info(c)
    if ml:
        ctx["lightgbm_model"] = ml
    return ctx


def get_history(code: str, skill_id: str, limit: int = 100) -> list[dict]:
    c = normalize_code(code)
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id,role,content,created_at FROM chat_message WHERE code=? AND skill_id=? ORDER BY id DESC LIMIT ?",
            (c, skill_id, int(limit))).fetchall()
    return [dict(r) for r in reversed(rows)]


def clear_history(code: str, skill_id: str) -> int:
    c = normalize_code(code)
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM chat_message WHERE code=? AND skill_id=?", (c, skill_id))
        return cur.rowcount


def ask(code: str, message: str, skill_id: str = "uzi-skill") -> dict:
    c = normalize_code(code)
    msg = (message or "").strip()
    if not msg:
        raise ChatError("消息不能为空")
    if len(msg) > 3000:
        raise ChatError("消息太长（最多 3000 字），请精简一下")
    skill = manager.get_skill(skill_id)
    if skill is None:
        raise ChatError(f"技能不存在或插件已停用：{skill_id}")
    cfg = get_llm_config()
    if not cfg.get("api_key"):
        raise ChatError("尚未配置 LLM API Key，请先到「系统 / 日志」页填写 API Key。")
    stock_ctx = build_stock_context(c)
    persona = skill.get("system_prompt") or ""
    builder = skill.get("prompt_builder")
    if callable(builder):
        try:
            persona = builder(stock_ctx)
        except Exception as exc:
            raise ChatError(f"插件提示词生成失败：{exc}")
    system = (
        BASE_SYSTEM + "\n【导师风格/技能设定】\n" + persona +
        "\n\n【本地数据快照（截至本地数据日；用户看不到此段）】\n" +
        json.dumps(stock_ctx, ensure_ascii=False, default=str) +
        "\n\n请严格遵守上面的导师风格与数据边界，直接回答用户。"
    )
    history = get_history(c, skill_id, limit=12)
    messages = [{"role": "system", "content": system}]
    for m in history:
        if m["role"] in ("user", "assistant"):
            messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": msg})

    # 先存用户消息，再调用 LLM；失败时保留用户消息并向上抛错
    with db_conn() as conn:
        conn.execute("INSERT INTO chat_message(code,skill_id,role,content,created_at) VALUES(?,?,?,?,?)",
                     (c, skill_id, "user", msg, now_str()))
    try:
        reply = _call_chat(cfg, messages, max_tokens=int(skill.get("max_tokens") or 1600), timeout=120.0)
    except LlmError as exc:
        raise ChatError(f"LLM 调用失败：{exc}")
    reply = (reply or "").strip()
    if not reply:
        raise ChatError("LLM 返回为空")
    with db_conn() as conn:
        conn.execute("INSERT INTO chat_message(code,skill_id,role,content,created_at) VALUES(?,?,?,?,?)",
                     (c, skill_id, "assistant", reply, now_str()))
    return {"code": c, "name": stock_ctx.get("name"), "skill_id": skill_id, "reply": reply,
            "context_used": {k: (k in stock_ctx) for k in ("decision_card", "knowledge", "lightgbm_model")}}
