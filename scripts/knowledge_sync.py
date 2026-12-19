# -*- coding: utf-8 -*-
"""同步股票知识库：公司资料 / 财务摘要 / 公告 / 新闻 / 资金流。

用法:
    python scripts/knowledge_sync.py                     # 当前自选（演示股自动跳过）
    python scripts/knowledge_sync.py --codes 600519,000001 --days 365 --force-profile
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import init_db  # noqa: E402
from app.providers import normalize_code, sync_knowledge  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="", help="逗号分隔代码；默认全部自选")
    ap.add_argument("--days", type=int, default=365, help="公告回溯天数")
    ap.add_argument("--force-profile", action="store_true", help="强制刷新公司资料（默认30天内跳过）")
    args = ap.parse_args()
    init_db()
    if args.codes:
        codes = [normalize_code(c) for c in args.codes.split(",") if c.strip()]
    else:
        from app.db import db_conn
        with db_conn() as conn:
            codes = [r["code"] for r in conn.execute("SELECT code FROM watchlist ORDER BY code").fetchall()]
    for code in codes:
        try:
            res = sync_knowledge(code, announcement_days=args.days, force_profile=args.force_profile)
            print(code, json.dumps(res, ensure_ascii=False))
        except Exception as exc:
            print(code, "ERROR", str(exc)[:200])


if __name__ == "__main__":
    main()
