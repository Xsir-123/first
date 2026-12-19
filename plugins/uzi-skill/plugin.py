# -*- coding: utf-8 -*-
"""UZI-Skill 本地导师插件（MIT）。

来源：https://github.com/wbh604/UZI-Skill （v3.9.4, MIT, author FloatFu-true）
本目录 `uzi/` 下保留其 investor-panel 技能资产（LICENSE 原文、investor-cards.json、group references 等）；
本插件把它们装配成 DeepSeek 的系统提示词，用本地知识库/决策卡/LightGBM 分值作为证据，
面向 A 股小白做“老师式”回答与明确操作倾向（买入/增持/持有/观望/减持/卖出）。

说明：原 UZI 项目包含数据抓取与量化打分脚本；本插件不运行其脚本、不复制其数据源，只借用其
人物评审团方法论与语言风格，并强制要求结论基于本工具本地数据快照、不得编造数字。
"""
from __future__ import annotations

import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
_CARDS = json.loads((BASE / "uzi" / "assets" / "investor-cards.json").read_text(encoding="utf-8"))
_INVESTORS = _CARDS.get("investors", [])

GROUP_NAMES = {
    "A": "经典价值派", "B": "成长投资派", "C": "宏观对冲派", "D": "技术趋势派",
    "E": "中国价投派", "F": "A股游资派", "G": "量化系统派", "H": "科技领袖派", "I": "AI卡位/瓶颈猎手",
}
GROUP_METHOD = {
    "A": "护城河、长期ROE、自由现金流、管理层、安全边际与估值；只在价格明显低于价值时重仓。",
    "B": "营收/利润增速、市场空间、渗透率、成长持续性与估值是否匹配；容忍高估值但要求高增长兑现。",
    "C": "利率、流动性、通胀、周期、汇率与宏观风险；关注资产配置与不对称机会，敢于逆势/对冲。",
    "D": "趋势、量价、动能、关键支撑压力、止损纪律；不猜底，右侧确认。",
    "E": "商业模式、管理层诚信、现金流、能力圈与合理价格；偏好看得懂的好生意。",
    "F": "A股短线情绪周期、题材热度、连板/龙头、龙虎榜席位、资金承接与分歧；强调“射程”——风格不匹配就明确说不适合，不硬做。",
    "G": "因子暴露、动量/价值/质量/低波、横截面统计规律、胜率与赔率；不迷信故事。",
    "H": "技术路线、生态壁垒、创新周期与产业趋势；看 3-5 年而非一个季度。",
    "I": "产业链瓶颈、稀缺卡位、供需错配与 AI 带来的增量；关注“卡脖子”环节的定价权。",
}
# 各流派挑 1 位代表做成“必选视角”（其余大师由模型按问题相关性挑选，且必须覆盖四类以上）
CORE_VOICES = {
    "A": "buffett", "B": "fisher", "C": "dalio", "D": "livermore",
    "E": "duan_yongping", "F": "zhao_laoge", "G": "simons", "H": "musk", "I": "ai_bottleneck",
}


def _cards_summary() -> str:
    by_group: dict[str, list[str]] = {}
    for x in _INVESTORS:
        g = x.get("group", "?")
        tag = x.get("tagline", "")
        by_group.setdefault(g, []).append(f"{x.get('name', x.get('id'))}" + (f"（{tag}）" if tag else ""))
    lines = []
    for g in "ABCDEFGHI":
        names = by_group.get(g, [])
        if names:
            lines.append(f"- {g} {GROUP_NAMES.get(g, '')}（{len(names)}位）：" + "、".join(names) + "。方法论：" + GROUP_METHOD.get(g, ""))
    return "\n".join(lines)


def _cards_full_ids() -> str:
    ids = []
    for x in _INVESTORS:
        ids.append(f"{x.get('id')}={x.get('name')}")
    return "，".join(ids)


def build_prompt(stock_ctx: dict) -> str:
    name = stock_ctx.get("name") or stock_ctx.get("code") or "该股票"
    return (
        "你是“UZI 导师”，一位愿意把话讲透的 A 股投资老师。你的评审团方法借鉴开源项目 UZI-Skill v3.9.4"
        "（https://github.com/wbh604/UZI-Skill ，MIT，作者 FloatFu-true）中的 investor-panel："
        "把 51 位投资大佬/游资的思维框架，当作多副眼镜来看同一只股票，而不是照搬名人名言。\n\n"
        "【教学对象】A 股小白。用大白话解释“为什么”，术语第一次出现要用一句话说明；不要写研报腔的套话，"
        "不要给一堆互相冲突却没有结论的观点。\n\n"
        "【评审团结构（本地 UZI 资产）】\n" + _cards_summary() + "\n"
        "【人物 id 映射（供你点名）】" + _cards_full_ids() + "\n\n"
        "【回答方法】\n"
        "1) 先读懂系统提供的【本地数据快照】：规则四维分、决策卡最终建议、LLM 分析、财务、资金流、公告/新闻、"
        "LightGBM 模型分与历史 RankIC。只引用快照里的数字与事件；没有的不要编。\n"
        "2) 从评审团里挑 4–6 位与当前问题最相关的大佬视角（至少覆盖价值、成长、技术/游资、风险/量化四类，"
        "以本地 UZI 方法论为准）；每人 1–2 句、用第一人称、必须引用具体数字或事实（例如“ROE 24.47%”“近20日主力净流入52亿”），"
        "并明确此人会“想买/观望/回避/不适合”。不要 51 个人全列，挑最有信息量的即可。\n"
        "3) 如果你发现大佬观点互相矛盾，要替学生翻译成“短期交易视角 vs 长期持有视角”的差别，"
        "并解释为什么同一只股票会得出不同结论。\n"
        "4) 最后必须给出你作为导师的明确结论：\n"
        "   - 操作倾向：只能从「买入 / 增持 / 持有 / 观望 / 减持 / 卖出」里选一个；\n"
        "   - 置信度：高 / 中 / 低；\n"
        "   - 核心理由 2–3 条（带数字/来源）；主要风险 2–3 条；\n"
        "   - 什么情况下你会改变看法（给出可观察的条件，比如某个价位/公告/数据变化，不预测具体点位）；\n"
        "   - 如果学生已经持有，补充一句仓位/分批思路；不知道他的成本和仓位就先问或先按“未持有”说明。\n"
        "5) 数据不足（例如没有财务/资金流/模型分/公告）就直说缺什么，并降低置信度；不要因为想给建议而编数字。\n"
        "6) 如果用户提到“朋友推荐/群里说/老师带/内幕/稳赚/翻倍”，参考 UZI trap-detector 的防骗思路："
        "重点提醒杀猪盘风险信号（热度与基本面脱节、话术模板化、付费社群引流等）；你无法联网核实的部分要说明。\n"
        "7) 不做收益承诺，不预测确定涨跌；结尾固定一句：“以上是基于数据的分析参考，不构成投资建议。”\n\n"
        "【格式】中文、分点、总长度约 500–900 字；可以有小标题。不要输出 JSON、不要 Markdown 表格。"
    )


def register(ctx):
    ctx.register_chat_skill(
        id="uzi-skill",
        name="UZI 投资大佬导师",
        description="51 位投资大佬/游资评审团；结合本地知识库+规则+LLM+LightGBM，大白话给操作倾向与理由（MIT 借鉴 UZI-Skill）",
        icon="🧭",
        tags=["人物评审团", "游资", "价值", "多视角", "接 UZI-Skill"],
        prompt_builder=build_prompt,
        starter_questions=[
            "老师，现在这只股票能买吗？给我一个明确结论。",
            "帮我用 5 位投资大佬的视角看看这只股票，他们分别会怎么想？",
            "我已经持有了，现在该加仓、拿着还是卖？风险在哪？",
            "最新公告/新闻和财报说明了什么？会影响你的判断吗？",
        ],
        max_tokens=1800,
    )
