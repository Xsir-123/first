# -*- coding: utf-8 -*-
"""每日任务：更新自选股数据 + 生成决策卡（配置了 LLM 则综合分析）。

用法:
    python scripts/daily_run.py
    python scripts/daily_run.py --no-llm
    python scripts/daily_run.py --codes 600519,000001
计划任务示例（Windows，每天 17:30）:
    schtasks /Create /SC DAILY /ST 17:30 /TN "astock_daily" ^
      /TR "D:\\deepseekharnesswork\\股票\\astock\\.venv\\Scripts\\python.exe D:\\deepseekharnesswork\\股票\\astock\\scripts\\daily_run.py"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.jobs import run_daily  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-llm", action="store_true", help="只使用规则结论，不调用 LLM")
    ap.add_argument("--codes", default="", help="逗号分隔的代码；不传则用自选列表")
    args = ap.parse_args()
    init_db()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] or None
    summary = run_daily(use_llm=not args.no_llm, codes=codes)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
