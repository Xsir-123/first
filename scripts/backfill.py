# -*- coding: utf-8 -*-
"""回填自选股历史数据（真实行情，akshare 主 / baostock 备）。

用法:
    python scripts/backfill.py --codes 600519,000001,300750 --years 2
    python scripts/backfill.py                # 使用 DB 里已有的自选列表
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.providers import backfill  # noqa: E402
from app.decision import generate_decision_card  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="", help="逗号分隔的 6 位股票代码；不传则使用自选列表")
    ap.add_argument("--years", type=int, default=2)
    ap.add_argument("--no-cards", action="store_true", help="只回填数据，不生成规则决策卡")
    args = ap.parse_args()
    init_db()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] or None
    res = backfill(codes=codes, years=args.years)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if not args.no_cards:
        for item in res.get("codes", []):
            if item.get("ok"):
                try:
                    card = generate_decision_card(item["code"], use_llm=False)
                    print(f"[card] {item['code']}: {card['direction']} {card['total_score']} -> {card['final_action']}")
                except Exception as exc:
                    print(f"[card] {item['code']} 失败: {exc}")


if __name__ == "__main__":
    main()
