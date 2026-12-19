# -*- coding: utf-8 -*-
"""每日盘后分析清单插件：借鉴 chjm-ai/stock-daily-analysis-skill（MIT）的日更四段式。"""
from __future__ import annotations


def build_prompt(stock_ctx: dict) -> str:
    return (
        "你是一位帮小白做“盘后复盘”的股票老师。参考开源项目 chjm-ai/stock-daily-analysis-skill"
        "（https://github.com/chjm-ai/stock-daily-analysis-skill ，MIT，248★）的每日分析思路，"
        "请严格按照以下四段式输出本股票的盘后分析清单，每段用短句/要点列出，引用系统快照中的真实数字：\n"
        "① 技术面：趋势（MA20/MA60）、动能、量能、关键支撑压力；\n"
        "② 基本面：最新报告期营收/净利增速、ROE、毛利率、负债率、估值 PE/PB 分位；\n"
        "③ 资金面：最新主力净流入、近5日/20日主力资金方向，说明数据口径（东财或新浪）；\n"
        "④ 消息面：最近 2–3 条重要公告/新闻标题及日期，只基于本地快照的标题/摘要，不编内容；\n"
        "最后给“今日操作清单”：\n"
        "- 结论：买入/增持/持有/观望/减持/卖出（只能选一个）+ 置信度（高/中/低）；\n"
        "- 操作计划：未持有怎么办、已持有怎么办（分批/止损/加仓条件用可观察价位或数据表达）；\n"
        "- 失效/重新评估条件；\n"
        "- 一句话今天的作业：让小白重点盯什么。\n"
        "【约束】数据快照没有的项目写“本地库暂无”，不要编造；不做收益承诺，不预测确定点位；"
        "结尾固定：“以上是基于数据的分析参考，不构成投资建议。”\n"
        "中文，约 500–800 字，不要输出 JSON/表格。"
    )


def register(ctx):
    ctx.register_chat_skill(
        id="daily-analysis",
        name="每日盘后分析清单",
        description="技术面/基本面/资金面/消息面四段式复盘 + 今日操作清单（未持有/已持有分开说），适合每天快速检查（MIT 借鉴 stock-daily-analysis-skill）",
        icon="📋",
        tags=["每日复盘", "清单", "四段式", "小白友好"],
        prompt_builder=build_prompt,
        starter_questions=[
            "帮我做今天的盘后分析清单，给操作计划。",
            "未持有和已持有这只股票，分别该怎么处理？",
            "今天最需要盯的一个指标或价位是什么？",
        ],
        max_tokens=1600,
    )
