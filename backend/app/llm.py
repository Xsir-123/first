# -*- coding: utf-8 -*-
"""LLM 综合分析（OpenAI 兼容接口，默认 DeepSeek）。

设计原则：
- LLM 只基于我们提供的已计算数据做综合判断与解释，不允许编造数字；
- 输出结构化 JSON（建议动作/置信度/摘要/理由/风险），便于入库与展示；
- 未配置 API Key 或调用失败时不影响规则结论：final_action 回退到规则建议；
- 规则结论与 LLM 结论冲突时，最终动作统一收敛为「观望」并在 fusion_note 说明。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional

import httpx

from .config import get_llm_config

logger = logging.getLogger(__name__)

ALLOWED_ACTIONS = ["买入", "增持", "持有", "观望", "减持", "卖出"]
ALLOWED_CONFIDENCE = ["高", "中", "低"]
_CONF_LEVEL = {"高": 3, "中": 2, "低": 1}
_CONF_BY_LEVEL = {3: "高", 2: "中", 1: "低"}


class LlmError(RuntimeError):
    pass


class LlmNotConfigured(LlmError):
    pass


SYSTEM_PROMPT = (
    "你是一名谨慎、客观的 A 股投研分析助手。你只能使用用户提供的 JSON 数据进行分析，"
    "不得编造任何未提供的行情、财务或新闻数据。你要结合规则打分、技术指标、估值、市场环境以及"
    "风险点，给出一个明确的操作倾向。输出必须是一个严格的 JSON 对象，不要输出 JSON 之外的任何文字。\n"
    "JSON 字段要求：\n"
    "{\n"
    '  "action": "买入|增持|持有|观望|减持|卖出",\n'
    '  "confidence": "高|中|低",\n'
    '  "summary": "两到三句话的综合判断，说明主要依据和主要风险",\n'
    '  "reasons": ["看多/支持理由，最多3条"],\n'
    '  "risks": ["风险或看空理由，最多3条"]\n'
    "}\n"
    "决策纪律：\n"
    "1) 若规则结论与数据存在明显矛盾，优先选择「观望」并降低置信度；\n"
    "2) 若数据不完整或处于数据不足状态，应给出「观望」与低置信度；\n"
    "3) 不承诺收益，不使用「必涨」「必然」等措辞；\n"
    "4) 给出的每条理由都必须能追溯到输入数据中的字段或规则解释；\n"
    "5) 如果输入里有 knowledge（公司资料、财务报告、资金流、近期公告与新闻），请把它作为综合分析的一部分："
    "结合行业与主营业务、最近几期营收/净利/ROE/负债率的变化、主力资金近5/20日流向、以及近期公告与新闻标题来判断；"
    "引用时注明是报告期财务或哪一天的资金流/公告/新闻；财务数据是报告期口径，注意最新单季/累计值（如三季报为年初至报告期末累计）；"
    "公告/新闻只作为事件线索，不要臆测正文未提供的内容；缺失的部分就写未提供。"
)


def build_messages(context: dict) -> list[dict]:
    user_content = (
        "请基于以下 A 股个股的结构化数据做综合分析并给出操作建议。\n"
        "数据如下（JSON）：\n" + json.dumps(context, ensure_ascii=False, indent=1) + "\n\n"
        "请只输出符合要求的 JSON 对象。"
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _call_chat(config: dict, messages: list[dict], max_tokens: int = 1200, timeout: float = 60.0) -> str:
    """调用 OpenAI 兼容的 /chat/completions。独立函数便于测试 mock。"""
    base = (config.get("base_url") or "").rstrip("/")
    url = base + "/chat/completions"
    payload = {
        "model": config.get("model") or "deepseek-chat",
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {config['api_key']}", "Content-Type": "application/json"}
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=float(timeout))
    except Exception as exc:
        raise LlmError(f"调用 LLM 失败: {type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise LlmError(f"LLM 返回 HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
        return data["choices"][0]["message"]["content"]
    except Exception as exc:
        raise LlmError(f"解析 LLM 响应失败: {exc}") from exc


def extract_json(text: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise LlmError("LLM 返回为空")
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{.*\}", s, flags=re.S)
    if not m:
        raise LlmError("LLM 返回中未找到 JSON")
    try:
        obj = json.loads(m.group(0))
    except Exception as exc:
        raise LlmError(f"LLM 返回的 JSON 无法解析: {exc}") from exc
    if not isinstance(obj, dict):
        raise LlmError("LLM 返回的 JSON 不是对象")
    return obj


def normalize_llm_result(obj: dict) -> dict:
    action = str(obj.get("action", "")).strip()
    if action not in ALLOWED_ACTIONS:
        raise LlmError(f"LLM 返回了不支持的操作建议: {action!r}")
    conf = str(obj.get("confidence", "中")).strip()
    if conf not in ALLOWED_CONFIDENCE:
        conf = "中"
    summary = str(obj.get("summary", "")).strip()
    if not summary:
        raise LlmError("LLM 返回缺少 summary")
    def _list(v):
        if isinstance(v, list):
            out = [str(x).strip() for x in v if str(x).strip()]
        elif isinstance(v, str) and v.strip():
            out = [v.strip()]
        else:
            out = []
        return out[:5]
    reasons = _list(obj.get("reasons"))
    risks = _list(obj.get("risks"))
    return {"action": action, "confidence": conf, "summary": summary, "reasons": reasons, "risks": risks}


def analyze_with_llm(context: dict, config: Optional[dict] = None) -> dict:
    """返回规范化后的 LLM 结果字典；未配置或出错抛 LlmError / LlmNotConfigured。"""
    cfg = config or get_llm_config()
    if not cfg.get("api_key"):
        raise LlmNotConfigured("未配置 LLM API Key")
    messages = build_messages(context)
    content = _call_chat(cfg, messages)
    obj = extract_json(content)
    result = normalize_llm_result(obj)
    result["model"] = cfg.get("model") or ""
    return result


def _stance(action: str) -> str:
    if action in ("买入", "增持"):
        return "bull"
    if action in ("卖出", "减持"):
        return "bear"
    return "neutral"


def fuse(rule_direction: str, rule_action: str, rule_confidence: str,
         llm_result: Optional[dict]) -> dict:
    """规则结论 + LLM 结论 -> 最终建议。"""
    if llm_result is None:
        return {"final_action": rule_action, "final_confidence": rule_confidence,
                "fusion_note": "未使用 LLM 综合判断，最终建议采用规则结论。", "conflict": False}
    if rule_direction == "数据不足":
        return {"final_action": "观望", "final_confidence": "低",
                "fusion_note": "规则数据不足，最终建议观望。", "conflict": False}
    llm_action = llm_result.get("action")
    llm_conf = llm_result.get("confidence", "中")
    rs = {"偏多": "bull", "偏空": "bear", "中性": "neutral"}.get(rule_direction, "neutral")
    ls = _stance(llm_action)
    conflict = False
    if rs == "bull":
        if ls == "bull":
            final_action, note = llm_action, "规则与 LLM 同向偏多，采用 LLM 操作建议。"
        elif ls == "neutral":
            final_action, note = "观望", "规则偏多、LLM 中性：综合为观望/持有观察。"
        else:
            final_action, note, conflict = "观望", "规则偏多、LLM 偏空：信号冲突，综合为观望。", True
    elif rs == "bear":
        if ls == "bear":
            final_action, note = llm_action, "规则与 LLM 同向偏空，采用 LLM 操作建议。"
        elif ls == "neutral":
            final_action, note = "观望", "规则偏空、LLM 中性：综合为观望。"
        else:
            final_action, note, conflict = "观望", "规则偏空、LLM 偏多：信号冲突，综合为观望。", True
    else:
        if ls == "bull":
            final_action, note, conflict = "观望", "规则中性、LLM 偏多：综合为观望（等待确认）。", True
        elif ls == "bear":
            final_action = llm_action if llm_action in ("卖出", "减持") else "减持"
            note = "规则中性、LLM 偏空：综合为减持/卖出。"
        else:
            final_action = llm_action if llm_action in ("持有", "观望") else "观望"
            note = "规则与 LLM 均偏中性：综合为观望/持有。"
    if conflict:
        final_conf = "低"
    else:
        final_conf = _CONF_BY_LEVEL.get(min(_CONF_LEVEL.get(rule_confidence, 2), _CONF_LEVEL.get(llm_conf, 2)), "中")
    return {"final_action": final_action, "final_confidence": final_conf,
            "fusion_note": note, "conflict": conflict}
